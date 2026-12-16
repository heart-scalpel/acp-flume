"""Optional stdio ACP delegation. Only the host supplies commands and credentials."""

import asyncio
import logging
import shutil
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Never

from acp import (
    PROTOCOL_VERSION,
    Agent,
    Client,
    RequestError,
    RequestPermissionResponse,
    spawn_agent_process,
    text_block,
)
from acp.schema import AgentMessageChunk, DeniedOutcome, TextContentBlock
from langchain_core.tools import BaseTool, ToolException, tool
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, TypeAdapter, field_validator

logger = logging.getLogger(__name__)
_MAX_RESPONSE = 128_000
type AgentName = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")]
type _EnvKey = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")]
type _Argument = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$")]


class ACPAgent(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, allow_inf_nan=False, hide_input_in_errors=True)
    command: str = Field(min_length=1)
    description: str = Field(min_length=1, max_length=1000, pattern=r"\S")
    args: tuple[_Argument, ...] = Field(default=(), repr=False)
    env: dict[_EnvKey, SecretStr] = Field(default_factory=dict, repr=False)
    timeout_seconds: float = Field(default=30, gt=0)

    @field_validator("command")
    @classmethod
    def executable(cls, value: str) -> str:
        # Resolve relative commands before switching to the per-call workspace.
        path = shutil.which(value)
        if not path:
            raise ValueError("ACP command not found or not executable")
        return str(Path(path).absolute())

    @field_validator("env")
    @classmethod
    def environment(cls, env: dict[str, SecretStr]) -> dict[str, SecretStr]:
        if any("\x00" in value.get_secret_value() for value in env.values()):
            raise ValueError("Invalid environment value")
        return env


class _Invocation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    agent: AgentName
    prompt: str = Field(min_length=1, max_length=16_000, pattern=r"\S")


class _Client(Client):
    def __init__(self, limit: int) -> None:
        self.session_id: str | None = None
        self.chunks: list[str] = []
        self.size = 0
        self.limit = limit

    def on_connect(self, conn: Agent) -> None:
        self.agent = conn

    async def session_update(self, session_id: str, update: object, **kwargs: object) -> None:
        if session_id != self.session_id or not isinstance(update, AgentMessageChunk):
            return
        if isinstance(update.content, TextContentBlock):
            text = update.content.text
            self.size += len(text)
            if text and self.size <= self.limit:
                self.chunks.append(text)

    async def request_permission(self, *args: object, **kwargs: object) -> RequestPermissionResponse:
        return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))

    async def _unsupported(self, *args: object, **kwargs: object) -> Never:
        raise RequestError.method_not_found("Unsupported ACP client capability")

    read_text_file = write_text_file = create_terminal = terminal_output = _unsupported
    release_terminal = kill_terminal = wait_for_terminal_exit = _unsupported
    create_elicitation = complete_elicitation = ext_method = ext_notification = _unsupported

    async def run(self, cwd: str, prompt: str) -> str:
        init = await self.agent.initialize(protocol_version=PROTOCOL_VERSION)
        if init.protocol_version != PROTOCOL_VERSION:
            raise ToolException("Incompatible ACP protocol")
        session = await self.agent.new_session(cwd=cwd)
        if not session.session_id.strip():
            raise ToolException("Missing ACP session ID")
        self.session_id = session.session_id
        response = await self.agent.prompt(session_id=session.session_id, prompt=[text_block(prompt)])
        result = "".join(self.chunks)
        if response.stop_reason != "end_turn" or not result.strip() or self.size > self.limit:
            raise ToolException("Incomplete ACP response")
        return result


async def _invoke(spec: ACPAgent, prompt: str, limit: int) -> str:
    client = _Client(limit)
    env = {key: value.get_secret_value() for key, value in spec.env.items()}
    transport = {"stderr": asyncio.subprocess.DEVNULL, "limit": 1_048_576, "shutdown_timeout": 0.5}
    with TemporaryDirectory(prefix="flume-acp-") as cwd:
        async with (
            asyncio.timeout(spec.timeout_seconds),
            spawn_agent_process(client, spec.command, *spec.args, cwd=cwd, env=env, transport_kwargs=transport),
        ):
            return await client.run(cwd, prompt)


def build_invoke_acp_agent_tool(
    agents: Mapping[str, ACPAgent], *, return_direct: bool = False, max_chars: int = _MAX_RESPONSE
) -> BaseTool:
    """Expose a fixed set of trusted ACP executables as one asynchronous LangChain tool."""
    registry = TypeAdapter(dict[AgentName, ACPAgent]).validate_python(dict(agents), strict=True)
    if not registry:
        raise ValueError("Configure at least one ACP agent")
    if max_chars < 1:
        raise ValueError("Expected a positive ACP response limit")
    choices = "\n".join(f"- {name}: {spec.description}" for name, spec in registry.items())

    @tool(
        args_schema=_Invocation,
        return_direct=return_direct,
        description=f"Delegate a self-contained task to a named agent.\n{choices}",
    )
    async def invoke_acp_agent(agent: str, prompt: str) -> str:
        spec = registry.get(agent)
        if spec is None:
            raise ToolException("Unknown ACP agent")
        try:
            return await _invoke(spec, prompt, min(max_chars, _MAX_RESPONSE))
        except TimeoutError:
            logger.warning("ACP agent=%s timed out", agent)
            raise
        except RequestError as exc:
            code = exc.code if type(exc.code) is int else None
            logger.warning("ACP agent=%s request failed code=%s", agent, code)
            raise ToolException("ACP request failed") from None
        except Exception as exc:
            # Agent errors and stderr may contain task data, environment values or credentials.
            logger.warning("ACP agent=%s error=%s", agent, type(exc).__name__)
            raise ToolException("ACP invocation failed") from None

    return invoke_acp_agent
