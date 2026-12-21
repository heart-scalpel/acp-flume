"""Host-only project selection and one-time native prompts for the Codex skill.

The Web service gets an opaque project identifier. It cannot supply a path,
answer a prompt, or turn an ordinary request into a project launch by itself.
"""

import asyncio
import fcntl
import hashlib
import json
import logging
import os
import socket
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from acp import schema as rpc
from pydantic import Field, SecretStr, TypeAdapter, ValidationError

from acp_flume.acp import ACPAgent, AgentName

from .models import Contract, Id, ModelState, Problem, ProjectId, ProjectTask, uid

logger = logging.getLogger(__name__)
_DIRECTORY = Path(__file__).resolve().parents[2] / ".local/desk"
_PERMISSION_SECONDS = 180
_MAX_LINE = 262_144


class Toolchain(Contract):
    """Save only the caller's tool lookup paths before uv activates Flume's own environment."""

    path: str | None = Field(default=None, max_length=32768, pattern=r"^[^\x00]+$", repr=False)
    virtual_env: str | None = Field(default=None, max_length=4096, pattern=r"^[^\x00]+$", repr=False)
    conda_prefix: str | None = Field(default=None, max_length=4096, pattern=r"^[^\x00]+$", repr=False)

    def configure(self, spec: ACPAgent) -> ACPAgent:
        env = {key.upper(): SecretStr(value) for key, value in self.model_dump(exclude_none=True).items()}
        return spec.model_copy(update={"env": {**env, **spec.env}})


class Register(Contract):
    kind: Literal["register"] = "register"
    thread: Id
    request: Id
    directory: str = Field(min_length=1, max_length=4096, repr=False)
    agents: list[AgentName] = Field(min_length=1, max_length=6)
    new_thread: bool = False
    toolchain: Toolchain = Field(default_factory=Toolchain)


class Inspect(Contract):
    kind: Literal["inspect"] = "inspect"
    thread: Id
    request: Id | None = None


class Decide(Contract):
    kind: Literal["decide"] = "decide"
    thread: Id
    permission: Id
    allow: bool


type Control = Annotated[Register | Inspect | Decide, Field(discriminator="kind")]
_CONTROL = TypeAdapter(Control)


class Permission(Contract):
    id: Id
    request: Id
    agent: AgentName
    directory: str = Field(repr=False)
    mode: str | None = None
    action: str
    details: str = Field(repr=False)
    expires_at: int


class Activity(Contract):
    agent: AgentName
    mode: str | None = None
    actual: ModelState | None = None
    tools: dict[str, int]


class Snapshot(Contract):
    project: ProjectId | None = None
    directory: str | None = None
    activity: list[Activity] = Field(default_factory=list)
    pending: list[Permission] = Field(default_factory=list)
    error: str | None = None


def _socket_path(port: int) -> str:
    # The skill and worker normally run at the checkout root. Unix socket
    # addresses on macOS are short even when the checkout path is long.
    path = _DIRECTORY / f"codex-{port}.sock"
    return min(str(path), os.path.relpath(path), key=len)


def control(port: int, message: Control) -> Snapshot:
    """Only invoked by the local skill. Never send these messages over the HTTP bridge."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(_socket_path(port))
            client.sendall(message.model_dump_json().encode() + b"\n")
            with client.makefile("rb") as stream:
                reply = Snapshot.model_validate_json(stream.readline(_MAX_LINE))
    except (OSError, ValidationError) as exc:
        raise RuntimeError("未连接本机项目服务。请核对工作台版本和运行状态，已提交的任务请勿重发。") from exc
    if reply.error:
        raise RuntimeError(reply.error)
    return reply


@dataclass
class _Pending:
    permission: Permission
    answer: asyncio.Future[bool]


@dataclass
class NativeRun:
    task: ProjectTask
    agent: str
    directory: Path
    toolchain: Toolchain
    mode: str | None = None
    actual: ModelState | None = None
    permission_problem: Problem | None = None
    pending: dict[str, _Pending] = field(default_factory=dict)
    tools: dict[str, str] = field(default_factory=dict)

    def tool(self, update: rpc.ToolCallStart | rpc.ToolCallProgress) -> None:
        # No raw inputs, file contents, thoughts, or terminal output in the activity record.
        if update.kind and (len(self.tools) < 1024 or update.tool_call_id in self.tools):
            self.tools[update.tool_call_id] = update.kind

    def activity(self) -> Activity:
        counts: dict[str, int] = {}
        for name in self.tools.values():
            counts[name] = counts.get(name, 0) + 1
        return Activity(agent=self.agent, mode=self.mode, actual=self.actual, tools=counts)

    async def confirm(self, action: str, details: str) -> bool:
        if not action.strip() or len(action) > 2048 or len(details.encode()) > 16_384 or len(self.pending) >= 8:
            self.permission_problem = Problem(
                403, "acp_permission_unavailable", "无法完整展示授权请求，已拒绝该操作。请将操作拆分后再试。"
            )
            logger.warning("Cannot present native approval safely request=%s", self.task.id)
            return False
        notice = Permission(
            id=uid(),
            request=self.task.id,
            agent=self.agent,
            directory=str(self.directory),
            mode=self.mode,
            action=action,
            details=details,
            expires_at=int(time.time()) + _PERMISSION_SECONDS,
        )
        answer: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self.pending[notice.id] = _Pending(notice, answer)
        try:
            async with asyncio.timeout(_PERMISSION_SECONDS):
                decision = await answer
                self.permission_problem = None
                return decision
        except TimeoutError:
            self.permission_problem = Problem(403, "acp_permission_expired", "本次授权已过期，未批准该操作。")
            logger.info("Native approval expired request=%s", self.task.id)
            return False
        finally:
            self.pending.pop(notice.id, None)

    async def permission(self, request: rpc.RequestPermissionRequest) -> rpc.RequestPermissionResponse:
        self.permission_problem = None
        call = request.tool_call
        allow = [o for o in request.options if o.kind == "allow_once"]
        deny = [o for o in request.options if o.kind == "reject_once"]
        choice = deny[0] if len(deny) == 1 else None
        if len({o.option_id for o in request.options}) != len(request.options):
            return rpc.RequestPermissionResponse(outcome=rpc.DeniedOutcome(outcome="cancelled"))
        if len(allow) == 1:
            raw: object = call.raw_input
            details: dict[str, object] = {"kind": call.kind, "paths": [p.path for p in call.locations or []]}
            if isinstance(raw, dict):
                details.update(
                    {k: raw[k] for k in ("command", "cmd", "args", "cwd", "path", "file_path", "url") if k in raw}
                )
            described = call.title or call.locations or len(details) > 2
            if described and await self.confirm(
                call.title or call.kind or "工具操作", json.dumps(details, ensure_ascii=False)
            ):
                choice = allow[0]
        if choice:
            return rpc.RequestPermissionResponse(
                outcome=rpc.AllowedOutcome(outcome="selected", option_id=choice.option_id)
            )
        return rpc.RequestPermissionResponse(outcome=rpc.DeniedOutcome(outcome="cancelled"))

    def cancel_prompts(self) -> None:
        for item in self.pending.values():
            if not item.answer.done():
                item.answer.cancel()


@dataclass
class _Launch:
    task: ProjectTask
    directory: Path
    agents: frozenset[str]
    new_thread: bool
    toolchain: Toolchain
    expires: float
    bound: bool = False
    runs: dict[str, NativeRun] = field(default_factory=dict)


class Projects:
    def __init__(self, port: int) -> None:
        self.port = port
        self.launches: dict[str, _Launch] = {}

    def _lookup(self, task: ProjectTask) -> _Launch:
        launch = self.launches.get(task.id)
        if not launch or launch.task != task or launch.expires <= time.monotonic():
            raise Problem(409, "project_missing", "本机项目委托无效或已过期。请先核对原任务。")
        return launch

    def bind(self, task: ProjectTask) -> Path:
        launch = self._lookup(task)
        if not launch.new_thread or launch.bound:
            raise Problem(409, "project_missing", "本机项目没有可用的新聊天委托。请先核对原任务。")
        launch.bound = True
        return launch.directory

    def take(self, task: ProjectTask, agent: str) -> NativeRun:
        launch = self._lookup(task)
        if agent not in launch.agents or agent in launch.runs:
            raise Problem(409, "project_missing", "本机项目委托无效、已使用或已过期。请先核对原任务。")
        run = NativeRun(task, agent, launch.directory, launch.toolchain)
        launch.runs[agent] = run
        return run

    def _handle(self, message: Control) -> Snapshot:
        now = time.monotonic()
        self.launches = {key: item for key, item in self.launches.items() if item.expires > now}
        if isinstance(message, Register):
            directory = Path(message.directory)
            if not directory.is_absolute() or not directory.is_dir():
                return Snapshot(error="发起项目目录不可用，任务未提交。")
            directory = directory.resolve(strict=True)
            project = hashlib.sha256(os.fsencode(directory)).hexdigest()
            task = ProjectTask(id=message.request, thread=message.thread, project=project)
            launch = self.launches.get(task.id)
            agents = frozenset(message.agents)
            if launch:
                if launch.task != task or launch.agents != agents or launch.new_thread != message.new_thread:
                    return Snapshot(error="该请求编号已用于另一项任务。")
            elif len(self.launches) >= 512:
                return Snapshot(error="项目委托过多，请稍后重试。")
            else:
                self.launches[task.id] = _Launch(
                    task, directory, agents, message.new_thread, message.toolchain, now + 3600
                )
            return Snapshot(project=project, directory=str(directory))
        pending: list[Permission] = []
        activity: list[Activity] = []
        location: str | None = None
        for item in self.launches.values():
            if item.task.thread != message.thread:
                continue
            if isinstance(message, Inspect) and message.request:
                if item.task.id != message.request:
                    continue
                location = str(item.directory)
                activity.extend(r.activity() for r in item.runs.values())
            for run in item.runs.values():
                for key, prompt in run.pending.items():
                    if prompt.answer.done() or prompt.permission.expires_at <= time.time():
                        continue
                    if isinstance(message, Decide) and message.permission == key:
                        prompt.answer.set_result(message.allow)
                        return Snapshot()
                    pending.append(prompt.permission)
        if isinstance(message, Decide):
            return Snapshot(error="授权已处理、已过期或不属于当前聊天。请先核对原任务。")
        return Snapshot(directory=location, activity=activity, pending=pending[:8])

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(5):
                data = _CONTROL.validate_json(await reader.readline())
                result = self._handle(data)
                writer.write(result.model_dump_json().encode() + b"\n")
                await writer.drain()
        except (OSError, ValueError, TimeoutError) as exc:
            logger.warning("Local project request failed error=%s", type(exc).__name__)
        finally:
            writer.close()

    @asynccontextmanager
    async def listen(self) -> AsyncIterator[None]:
        path = Path(_socket_path(self.port))
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True, mode=0o700)
        with path.with_suffix(".lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            server = await asyncio.start_unix_server(self._serve, path=str(path), limit=_MAX_LINE)
            try:
                await asyncio.to_thread(path.chmod, 0o600)
                async with server:
                    yield
            finally:
                await asyncio.to_thread(path.unlink, missing_ok=True)
