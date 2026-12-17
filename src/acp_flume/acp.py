"""Optional stdio ACP delegation. Only the host supplies commands and credentials."""

import asyncio
import logging
import shutil
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from acp import AGENT_METHODS, CLIENT_METHODS, PROTOCOL_VERSION, RequestError, text_block
from acp import schema as rpc
from acp.connection import Connection
from acp.stdio import spawn_stdio_connection
from acp.utils import request_model
from langchain_core.tools import BaseTool, ToolException, tool
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    WithJsonSchema,
    field_validator,
)

logger = logging.getLogger(__name__)
_MAX_RESPONSE = 128_000
# Each tuple starts with the ACP category, followed by IDs used when the category is omitted.
_SELECTORS = {"model": ("model",), "reasoning_effort": ("thought_level", "reasoning_effort", "effort")}
type AgentName = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")]
type _EnvKey = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")]
type _Argument = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$")]
type _Selection = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r"^[^\s\x00-\x1f\x7f]+$")]
type _Options = Sequence[rpc.SessionConfigOptionSelect | rpc.SessionConfigOptionBoolean]


class ACPAgent(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, allow_inf_nan=False, hide_input_in_errors=True)
    command: str = Field(min_length=1)
    description: str = Field(min_length=1, max_length=1000, pattern=r"\S")
    args: tuple[_Argument, ...] = Field(default=(), repr=False)
    env: dict[_EnvKey, SecretStr] = Field(default_factory=dict, repr=False)
    session_mode: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^\S+$")
    model: _Selection | None = None
    reasoning_effort: _Selection | None = None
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


class ACPSelector(BaseModel):
    """A single live selector. Keys in options are the values accepted by the agent."""

    model_config = ConfigDict(strict=True, frozen=True, hide_input_in_errors=True)
    id: _Selection
    current: str
    options: dict[_Selection, str]


def _selector(options: _Options, key: str) -> ACPSelector | None:
    ids = _SELECTORS[key]
    matches = [o for o in options if o.category == ids[0] or (o.category is None and o.id in ids)]
    if not matches:
        return None
    if len(matches) != 1 or not isinstance(matches[0], rpc.SessionConfigOptionSelect):
        raise ToolException(f"Invalid ACP {key} selector")
    option = matches[0]
    if option.id == "mode":
        raise ToolException("Conflicting ACP session option IDs")
    choices: dict[str, str] = {}
    for entry in option.options:
        for item in entry.options if isinstance(entry, rpc.SessionConfigSelectGroup) else [entry]:
            if item.value in choices:
                raise ToolException(f"Duplicate ACP {key} option")
            choices[item.value] = item.name
    return ACPSelector(id=option.id, current=option.current_value, options=choices)


async def _configure(conn: Connection, session: rpc.NewSessionResponse, spec: ACPAgent) -> _Options:
    options: _Options = session.config_options or []
    expected: dict[str, str] = {}
    # The model can replace the effort selector. Use each complete response as the next snapshot.
    for key, value in (("mode", spec.session_mode), ("model", spec.model), ("reasoning_effort", spec.reasoning_effort)):
        if value is None:
            continue
        config_id = "mode"
        if key != "mode":
            selector = _selector(options, key)
            if selector is None or value not in selector.options:
                raise ToolException(f"Unavailable ACP {key}. Check --list-models for the selected model")
            config_id = selector.id
        if config_id in expected:
            raise ToolException("Conflicting ACP session option IDs")
        expected[config_id] = value
        change = rpc.SetSessionConfigOptionSelectRequest(
            config_id=config_id, session_id=session.session_id, value=value
        )
        result = await request_model(
            conn, AGENT_METHODS["session_set_config_option"], change, rpc.SetSessionConfigOptionResponse
        )
        options = result.config_options
        for field, selected in expected.items():
            if [opt.current_value for opt in options if opt.id == field] != [selected]:
                raise ToolException(f"ACP session settings were not confirmed after setting {key}")
    return options


class _Client:
    def __init__(self, limit: int) -> None:
        self.session_id: str | None = None
        self.chunks: list[str] = []
        self.size = 0
        self.limit = limit
        self.invalid = False

    async def handle(self, method: str, params: object, is_notification: bool) -> rpc.RequestPermissionResponse | None:
        if not is_notification:
            if method == CLIENT_METHODS["session_request_permission"]:
                return rpc.RequestPermissionResponse(outcome=rpc.DeniedOutcome(outcome="cancelled"))
            raise RequestError.method_not_found("Unsupported ACP client capability")

        # Adapters also push account and quota updates. Only session messages belong to the tool result.
        if method != CLIENT_METHODS["session_update"] or self.session_id is None:
            return None
        try:
            notice = rpc.SessionNotification.model_validate(params)
        except ValidationError:
            # Never include the raw notification in the SDK's exception log.
            self.invalid = True
            return None
        update = notice.update
        if notice.session_id != self.session_id or not isinstance(update, rpc.AgentMessageChunk):
            return None
        if isinstance(update.content, rpc.TextContentBlock):
            text = update.content.text
            self.size += len(text)
            if text and self.size <= self.limit:
                self.chunks.append(text)
        return None

    async def start(self, conn: Connection, cwd: str, spec: ACPAgent) -> _Options:
        hello = rpc.InitializeRequest(protocol_version=PROTOCOL_VERSION, client_capabilities=rpc.ClientCapabilities())
        init = await request_model(conn, AGENT_METHODS["initialize"], hello, rpc.InitializeResponse)
        if init.protocol_version != PROTOCOL_VERSION:
            raise ToolException("Incompatible ACP protocol")
        new = rpc.NewSessionRequest(cwd=cwd, mcp_servers=[])
        session = await request_model(conn, AGENT_METHODS["session_new"], new, rpc.NewSessionResponse)
        if not session.session_id.strip():
            raise ToolException("Missing ACP session ID")
        options = await _configure(conn, session, spec)
        self.session_id = session.session_id
        return options

    async def prompt(self, conn: Connection, prompt: str) -> str:
        if self.session_id is None:
            raise ToolException("Missing ACP session ID")
        task = rpc.PromptRequest(session_id=self.session_id, prompt=[text_block(prompt)])
        response = await request_model(conn, AGENT_METHODS["session_prompt"], task, rpc.PromptResponse)
        result = "".join(self.chunks)
        if self.invalid or response.stop_reason != "end_turn" or not result.strip() or self.size > self.limit:
            raise ToolException("Incomplete ACP response")
        return result


@asynccontextmanager
async def _session(spec: ACPAgent, client: _Client) -> AsyncIterator[tuple[Connection, _Options]]:
    env = {key: value.get_secret_value() for key, value in spec.env.items()}
    try:
        with TemporaryDirectory(prefix="flume-acp-") as cwd:
            async with (
                asyncio.timeout(spec.timeout_seconds),
                spawn_stdio_connection(
                    client.handle,
                    spec.command,
                    *spec.args,
                    cwd=cwd,
                    env=env,
                    stderr=asyncio.subprocess.DEVNULL,
                    limit=1_048_576,
                    shutdown_timeout=0.5,
                ) as (conn, _),
            ):
                options = await client.start(conn, cwd, spec)
                yield conn, options
    except (TimeoutError, ToolException):
        raise
    except RequestError as exc:
        code = exc.code if type(exc.code) is int else None
        logger.warning("ACP request failed code=%s", code)
        raise ToolException("ACP request failed") from None
    except Exception as exc:
        # Agent errors and stderr may contain task data, environment values or credentials.
        logger.warning("ACP invocation failed error=%s", type(exc).__name__)
        raise ToolException("ACP invocation failed") from None


async def list_models(spec: ACPAgent, *, model: str | None = None) -> dict[str, ACPSelector]:
    """Inspect a fresh session without prompting, even when the configured selections are stale."""
    probe = ACPAgent.model_validate({**spec.model_dump(), "model": model, "reasoning_effort": None})
    async with _session(probe, _Client(0)) as (_, options):
        return {key: choice for key in _SELECTORS if (choice := _selector(options, key))}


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

    class Invocation(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
        agent: Annotated[AgentName, WithJsonSchema({"type": "string", "enum": list(registry)})]
        prompt: str = Field(min_length=1, max_length=16_000, pattern=r"\S")

    @tool(
        args_schema=Invocation,
        return_direct=return_direct,
        description=f"Delegate a self-contained task to a named agent.\n{choices}",
    )
    async def invoke_acp_agent(agent: str, prompt: str) -> str:
        spec = registry.get(agent)
        if spec is None:
            raise ToolException("Unknown ACP agent")
        logger.info("Invoking ACP agent=%s", agent)
        client = _Client(min(max_chars, _MAX_RESPONSE))
        try:
            async with _session(spec, client) as (conn, _):
                return await client.prompt(conn, prompt)
        except TimeoutError:
            logger.warning("ACP agent=%s timed out", agent)
            raise

    return invoke_acp_agent
