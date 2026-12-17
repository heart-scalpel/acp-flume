"""Validate the host-owned part of Sluice's immutable configuration."""

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, field_validator
from sluice import AppConfig
from sluice.core.config import Settings

from acp_flume import Limits
from acp_flume.acp import ACPAgent, AgentName
from examples.workspace import Workspace


class _Config(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True, allow_inf_nan=False)


class ChatModel(_Config):
    name: str = Field(min_length=1, pattern=r"\S")
    base_url: HttpUrl
    api_key: SecretStr = Field(min_length=1)
    temperature: float = Field(default=0, ge=0, le=2)
    timeout_seconds: float = Field(default=120, gt=0)

    @field_validator("base_url")
    @classmethod
    def check_url(cls, url: HttpUrl) -> HttpUrl:
        if url.username or url.password or url.query or url.fragment:
            raise ValueError("Use a model endpoint without credentials, query or fragment")
        return url


def _unfreeze(value: object) -> object:
    # Sluice freezes nested mappings. Strict Pydantic models require real dictionaries.
    if isinstance(value, Mapping):
        return {key: _unfreeze(item) for key, item in value.items()}
    return value


class Options(_Config):
    model: Literal["echo"] | ChatModel | None = None
    system_prompt: str = ""
    stream_tokens: bool = True
    limits: Limits = Field(default_factory=Limits)
    acp_agents: dict[AgentName, ACPAgent] = Field(default_factory=dict)
    insights: Workspace | None = None

    def direct_agents(self, app: AppConfig) -> set[str]:
        names = {agent.name for agent in app.agents} - {"default", "acp", "insights"}
        return names.intersection(self.acp_agents)

    @classmethod
    def parse(cls, app: AppConfig, settings: Settings) -> "Options":
        options = cls.model_validate(_unfreeze(app.extensions))
        if options.model == "echo":
            if not settings.is_development:
                raise ValueError("The echo model is for local development only")
            if options.insights:
                raise ValueError("The insights agent needs a chat model with tool calling")
            if options.acp_agents:
                raise ValueError("ACP agents need a chat model with tool calling")
        direct = options.direct_agents(app)
        if direct and not options.limits.max_tool_calls:
            raise ValueError("Direct ACP routes require a tool call")
        names = {agent.name for agent in app.agents}
        if options.model is None:
            if not direct or names != direct or options.insights:
                raise ValueError("Without extensions.model, only named ACP routes are available")
            return options
        expected = direct | ({"default", "insights"} if options.insights else {"default"})
        if app.get_agent("acp"):
            if not options.acp_agents:
                raise ValueError("The acp route requires extensions.acp_agents")
            if options.limits.max_model_calls < 2 or not options.limits.max_tool_calls:
                raise ValueError("The acp route needs a tool call and a reserved final model call")
            expected.add("acp")
        if names != expected:
            raise ValueError(f"Expected agents named {', '.join(sorted(expected))}")
        return options
