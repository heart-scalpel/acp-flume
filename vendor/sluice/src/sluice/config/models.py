"""Trusted Gateway configuration models.

These models describe infrastructure, routes and the engine-neutral execution
contract. Model providers, prompts and other engine or business settings belong
to the embedding service; it reads them from ``extensions``.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StringConstraints,
    field_validator,
    model_validator,
)

from sluice.config.database import DatabaseConfig
from sluice.config.deployment import DeploymentConfig, RunOwnershipConfig

StreamBridgeType = Literal["redis"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


def _freeze_extension(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze_extension(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_extension(item) for item in value)
    if isinstance(value, set):
        return frozenset(_freeze_extension(item) for item in value)
    return value


class AgentConfig(BaseModel):
    """A route registration with engine-neutral limits; no model or prompt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
    route: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
    # Overrides runtime.default_timeout_seconds; runtime.max_timeout_seconds still caps it.
    timeout_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_concurrency: int | None = Field(default=None, ge=1)
    output_destination: Literal["postgres", "telemetry"] = "postgres"
    # A hot-reloadable kill switch: a disabled route keeps its registration, so it
    # can stay the default Agent, but admits no new Run. Running Runs finish.
    enabled: bool = True

    @property
    def effective_route(self) -> str:
        return self.route or self.name


class RuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    default_timeout_seconds: float = Field(default=300, gt=0)
    max_timeout_seconds: float = Field(default=900, gt=0)

    @model_validator(mode="after")
    def validate_limits(self) -> "RuntimeConfig":
        if self.default_timeout_seconds > self.max_timeout_seconds:
            raise ValueError("default_timeout_seconds cannot exceed max_timeout_seconds")
        return self


class TracingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    workflow_name: str = "Sluice"
    sse_span_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None
    include_sensitive_data: bool = False


class LoggingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    level: LogLevel = "INFO"

    @field_validator("level", mode="before")
    @classmethod
    def normalize_level(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value


class StreamBridgeConfig(BaseModel):
    """Trusted process-scoped transport configuration for Gateway streams."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: StreamBridgeType = "redis"
    queue_maxsize: int = Field(default=2048, ge=1)
    # Publishes, lease refreshes and resume validation. The wait must stay below
    # the budget of an owned Redis operation, so a busy pool delays a write
    # briefly instead of failing it outright.
    command_pool_max_connections: int = Field(default=128, ge=1)
    command_pool_wait_seconds: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    # Also the per-instance limit on concurrent stream subscribers (SSE and /wait).
    # A slot is reserved before admission; with none free the request gets 503
    # and no Run is created. Size it to the peak number of open streams.
    subscription_pool_max_connections: int = Field(default=512, ge=1)
    subscription_pool_wait_seconds: float = Field(default=0.5, gt=0)
    delta_coalesce_ms: float = Field(default=40.0, ge=0)
    stream_ttl_seconds: int = Field(default=3600, ge=0)
    cleanup_delay_seconds: float = Field(default=600.0, gt=0)
    heartbeat_seconds: float = Field(default=15.0, gt=0)


class AppConfig(BaseModel):
    """One immutable trusted application configuration snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    config_version: int = Field(default=1, ge=1)
    default_agent: str = "default"
    agents: list[AgentConfig] = Field(min_length=1)
    deployment: DeploymentConfig = Field(default_factory=DeploymentConfig)
    run_ownership: RunOwnershipConfig = Field(default_factory=RunOwnershipConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    tracing: TracingConfig = Field(default_factory=TracingConfig)
    stream_bridge: StreamBridgeConfig = Field(default_factory=StreamBridgeConfig)
    # Opaque embedding-service configuration. The Gateway validates only its
    # own fields and carries this mapping through each immutable snapshot.
    extensions: Mapping[str, Any] = Field(default_factory=dict)

    _agents_by_name: dict[str, AgentConfig] = PrivateAttr(default_factory=dict)
    _agents_by_route: dict[str, AgentConfig] = PrivateAttr(default_factory=dict)

    @model_validator(mode="after")
    def build_indexes_and_validate_references(self) -> "AppConfig":
        if self.stream_bridge.command_pool_wait_seconds >= self.run_ownership.io_timeout_seconds:
            raise ValueError("command_pool_wait_seconds must be less than run_ownership.io_timeout_seconds")
        object.__setattr__(self, "extensions", _freeze_extension(self.extensions))
        agents_by_name = {agent.name: agent for agent in self.agents}
        agents_by_route = {agent.effective_route: agent for agent in self.agents}
        if len(agents_by_name) != len(self.agents):
            raise ValueError("agent names must be unique")
        if len(agents_by_route) != len(self.agents):
            raise ValueError("agent routes must be unique")
        if self.default_agent not in agents_by_name:
            raise ValueError(f"default agent is not configured: {self.default_agent}")
        if self.deployment.mode == "multi_instance":
            if self.database.backend != "postgres" or self.stream_bridge.type != "redis":
                raise ValueError("multi_instance requires PostgreSQL and Redis")
            minimum_ttl = max(
                self.runtime.max_timeout_seconds,
                self.stream_bridge.cleanup_delay_seconds,
                self.run_ownership.lease_seconds + self.run_ownership.grace_seconds
                + self.run_ownership.reconcile_interval_seconds,
            ) + 2 * self.run_ownership.lease_seconds
            if self.stream_bridge.stream_ttl_seconds < minimum_ttl:
                raise ValueError("multi_instance Redis TTL must cover execution, cleanup and lease recovery budgets")
        stream_bridge = self.stream_bridge
        if (
            stream_bridge.type == "redis"
            and stream_bridge.stream_ttl_seconds > 0
            and stream_bridge.stream_ttl_seconds
            < max(self.runtime.max_timeout_seconds, stream_bridge.cleanup_delay_seconds)
        ):
            raise ValueError(
                "Redis stream_ttl_seconds must be 0 or cover runtime.max_timeout_seconds "
                "and stream_bridge.cleanup_delay_seconds"
            )
        self._agents_by_name = agents_by_name
        self._agents_by_route = agents_by_route
        return self

    def get_agent(self, name: str) -> AgentConfig | None:
        return self._agents_by_name.get(name)

    def get_agent_by_route(self, route: str) -> AgentConfig | None:
        return self._agents_by_route.get(route)
