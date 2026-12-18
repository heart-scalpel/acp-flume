"""Optional stdio ACP delegation. Only the host supplies commands and credentials."""

import asyncio
import logging
import shutil
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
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
MAX_PROMPT_CHARS = 96_000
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
        self.on_text: Callable[[str], None] | None = None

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
                if self.on_text:
                    self.on_text(text)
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

    async def prompt(self, conn: Connection, prompt: str, on_text: Callable[[str], None] | None = None) -> str:
        if self.session_id is None:
            raise ToolException("Missing ACP session ID")
        self.chunks.clear()
        self.size = 0
        self.invalid = False
        self.on_text = on_text
        task = rpc.PromptRequest(session_id=self.session_id, prompt=[text_block(prompt)])
        try:
            response = await request_model(conn, AGENT_METHODS["session_prompt"], task, rpc.PromptResponse)
        finally:
            self.on_text = None
        result = "".join(self.chunks)
        if self.invalid or response.stop_reason != "end_turn" or not result.strip() or self.size > self.limit:
            raise ToolException("Incomplete ACP response")
        return result


@contextmanager
def _acp_errors() -> Iterator[None]:
    try:
        yield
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


@asynccontextmanager
async def _session(spec: ACPAgent, client: _Client) -> AsyncIterator[tuple[Connection, _Options]]:
    env = {key: value.get_secret_value() for key, value in spec.env.items()}
    async with AsyncExitStack() as stack:
        with _acp_errors():
            cwd = stack.enter_context(TemporaryDirectory(prefix="flume-acp-"))
            transport = spawn_stdio_connection(
                client.handle,
                spec.command,
                *spec.args,
                cwd=cwd,
                env=env,
                stderr=asyncio.subprocess.DEVNULL,
                limit=1_048_576,
                shutdown_timeout=0.5,
            )
            async with asyncio.timeout(spec.timeout_seconds):
                conn, _ = await stack.enter_async_context(transport)
                options = await client.start(conn, cwd, spec)
        yield conn, options


class ACPConversation:
    """One configured ACP session. A failed or interrupted turn retires the connection."""

    def __init__(self, client: _Client, conn: Connection, timeout: float) -> None:
        self._client = client
        self._conn = conn
        self._timeout = timeout
        self._ready = True

    async def prompt(
        self, prompt: str, *, on_text: Callable[[str], None] | None = None, max_input_chars: int = 16_000
    ) -> str:
        if not self._ready:
            raise ToolException("ACP session is busy or interrupted")
        if not prompt.strip() or len(prompt) > min(max_input_chars, MAX_PROMPT_CHARS):
            raise ValueError("Invalid ACP prompt length")
        self._ready = False
        with _acp_errors():
            async with asyncio.timeout(self._timeout):
                answer = await self._client.prompt(self._conn, prompt, on_text)
        self._ready = True
        return answer


@asynccontextmanager
async def open_conversation(spec: ACPAgent, *, max_chars: int = _MAX_RESPONSE) -> AsyncIterator[ACPConversation]:
    """Keep the temporary directory and the isolated stdio process alive across turns."""
    if max_chars < 1:
        raise ValueError("Expected a positive ACP response limit")
    client = _Client(min(max_chars, _MAX_RESPONSE))
    async with _session(spec, client) as (conn, _):
        yield ACPConversation(client, conn, spec.timeout_seconds)


async def list_models(spec: ACPAgent, *, model: str | None = None) -> dict[str, ACPSelector]:
    """Inspect a fresh session without prompting, even when the configured selections are stale."""
    probe = ACPAgent.model_validate({**spec.model_dump(), "model": model, "reasoning_effort": None})
    async with asyncio.timeout(spec.timeout_seconds), _session(probe, _Client(0)) as (_, options):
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
        try:
            async with asyncio.timeout(spec.timeout_seconds), open_conversation(spec, max_chars=max_chars) as session:
                return await session.prompt(prompt)
        except TimeoutError:
            logger.warning("ACP agent=%s timed out", agent)
            raise

    return invoke_acp_agent
