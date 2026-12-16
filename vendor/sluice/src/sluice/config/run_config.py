from pydantic import BaseModel, ConfigDict, Field

from sluice.config.models import AgentConfig, AppConfig, TracingConfig


class EffectiveRunConfig(BaseModel):
    """Immutable trusted configuration consumed by one Gateway Run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    config_version: int
    agent: AgentConfig
    timeout_seconds: float
    tracing: TracingConfig
    workflow_name: str
    sse_span_name: str
    trace_metadata: dict[str, str] = Field(default_factory=dict)


class RunConfigResolutionError(ValueError):
    pass


class RunConfigResolver:
    """Resolve one Run exclusively from trusted Gateway configuration."""

    @staticmethod
    def resolve(
        app_config: AppConfig,
        *,
        requested_agent_name: str | None = None,
        trace_metadata: dict[str, str] | None = None,
    ) -> EffectiveRunConfig:
        agent_name = requested_agent_name or app_config.default_agent
        agent = app_config.get_agent(agent_name)
        if agent is None:
            raise RunConfigResolutionError(f"Unknown agent: {agent_name}")
        runtime = app_config.runtime
        timeout_seconds = min(agent.timeout_seconds or runtime.default_timeout_seconds, runtime.max_timeout_seconds)
        return EffectiveRunConfig(
            config_version=app_config.config_version,
            agent=agent,
            timeout_seconds=timeout_seconds,
            tracing=app_config.tracing,
            workflow_name=app_config.tracing.workflow_name,
            sse_span_name=(
                app_config.tracing.sse_span_name
                if app_config.tracing.sse_span_name is not None
                else f"{app_config.tracing.workflow_name} / SSE"
            ),
            trace_metadata=dict(trace_metadata or {}),
        )
