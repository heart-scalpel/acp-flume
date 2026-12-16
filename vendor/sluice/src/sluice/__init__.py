"""Public embedding API for Sluice, the engine-neutral Agent Gateway."""

from sluice.agent_protocol import (
    Agent,
    AgentChunk,
    AgentFactory,
    AgentRequest,
    AgentRunContext,
    RuntimeBuilder,
    RuntimeBundle,
)
from sluice.app import create_app
from sluice.config import AppConfig, EffectiveRunConfig, TracingConfig, load_app_config
from sluice.config.nacos import ConfigSnapshot
from sluice.core.config import settings_from_environment
from sluice.core.observability import EventRecorder, RunEventGroup, RunTelemetry, TraceEvent
from sluice.core.tracing import TraceContext, bind_trace_context, get_traceparent
from sluice.core.usage_logging import UsageLogSpanProcessor
from sluice.events import EventType

__version__ = "0.1.0"

__all__ = [
    "create_app",
    "Agent",
    "AgentFactory",
    "AgentRequest",
    "AgentRunContext",
    "AgentChunk",
    "EventRecorder",
    "RunEventGroup",
    "RunTelemetry",
    "TraceEvent",
    "EventType",
    "EffectiveRunConfig",
    "RuntimeBundle",
    "RuntimeBuilder",
    "ConfigSnapshot",
    "AppConfig",
    "load_app_config",
    "TracingConfig",
    "TraceContext",
    "bind_trace_context",
    "get_traceparent",
    "UsageLogSpanProcessor",
    "settings_from_environment",
    "__version__",
]
