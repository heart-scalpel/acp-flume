"""The small, engine-neutral interface between Gateway and an external Agent.

The Gateway owns admission, persistence, streaming and lifecycle events. A
deployment may inject factories implementing this protocol; no business Agent
implementation is bundled in this package.
"""

from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any, Protocol

from sluice.config import EffectiveRunConfig
from sluice.config.nacos import NacosConfiguration
from sluice.core.observability import EventRecorder, RunTelemetry
from sluice.core.tracing import TraceContext
from sluice.events import EventType, StableEvent


@dataclass(frozen=True, slots=True)
class AgentRunContext:
    """Stable identity and admission time for one external Agent execution."""

    run_id: str
    session_id: str
    request_id: str
    user_id: str
    zone_id: str
    created_at: datetime
    trace_context: TraceContext
    message_id: str | None = None


@dataclass(frozen=True, slots=True)
class AgentRequest:
    """Complete engine-neutral input snapshot supplied to an Agent factory."""

    run: AgentRunContext
    platform_input: dict[str, Any]
    business_input: dict[str, Any]
    effective_config: EffectiveRunConfig


@dataclass(frozen=True, slots=True)
class AgentChunk:
    """A display event, or one final result consumed without publication."""

    type: str
    data: dict[str, Any]
    final: bool = False
    output: Any = None


class Agent(Protocol):
    def astream(self, request: AgentRequest) -> AsyncIterator[AgentChunk]: ...


class AgentFactory(Protocol):
    def __call__(self) -> Agent: ...


@dataclass(frozen=True, slots=True)
class RuntimeBundle:
    """Process-scoped registry of externally supplied Agent factories."""

    factories: Mapping[str, AgentFactory]
    event_recorder: RunTelemetry

    def __post_init__(self) -> None:
        object.__setattr__(self, "factories", MappingProxyType(dict(self.factories)))


GatewayRuntime = RuntimeBundle


class RuntimeBuilder(Protocol):
    """Build one generation of injected runtime resources from a config snapshot."""

    def __call__(self, snapshot: NacosConfiguration) -> AbstractAsyncContextManager[RuntimeBundle]: ...


class AgentFactoryResolutionError(LookupError):
    """Raised when configuration names a route without an injected factory."""


def build_gateway_runtime(
    factories: Mapping[str, AgentFactory] | None = None,
    *,
    event_recorder: RunTelemetry | None = None,
) -> GatewayRuntime:
    return RuntimeBundle(
        factories=factories or {},
        event_recorder=event_recorder or EventRecorder(),
    )


@asynccontextmanager
async def gateway_agents_runtime(
    _config: Any = None,
    *,
    factories: Mapping[str, AgentFactory] | None = None,
    event_recorder: RunTelemetry | None = None,
    **_ignored: Any,
):
    """Yield a runtime registry without importing or constructing business code."""

    yield build_gateway_runtime(factories, event_recorder=event_recorder)


def build_event_recorder(runtime: RuntimeBundle) -> RunTelemetry:
    return runtime.event_recorder


def resolve_agent_factory(agent_name: str, runtime: GatewayRuntime | None = None) -> AgentFactory:
    resolved = runtime or build_gateway_runtime()
    try:
        return resolved.factories[agent_name]
    except KeyError as exc:
        raise AgentFactoryResolutionError(
            f"Agent implementation is unavailable: {agent_name}"
        ) from exc


_AGENT_EVENT_TYPES = frozenset(
    {
        EventType.AGENT_UPDATED,
        EventType.MESSAGE_DELTA,
        EventType.MESSAGE_RICH_TEXT,
        EventType.MESSAGE_COMPLETED,
        EventType.TOOL_CALLED,
        EventType.TOOL_RESULT,
        EventType.HANDOFF_COMPLETED,
        EventType.GUARDRAIL_TRIGGERED,
        EventType.RETRACT,
        EventType.APPEND_DISCLAIMER,
        EventType.SHOW_CARD,
    }
)


def to_stable_event(chunk: AgentChunk) -> StableEvent:
    """Validate an Agent chunk and translate it into the public Gateway type."""

    try:
        event_type = EventType(chunk.type)
    except ValueError as exc:
        raise ValueError(f"Unsupported Agent event type: {chunk.type}") from exc
    if event_type not in _AGENT_EVENT_TYPES:
        raise ValueError(f"Agent cannot publish Run lifecycle event: {chunk.type}")
    return StableEvent(event_type, dict(chunk.data))
