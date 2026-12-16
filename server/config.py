"""Validate the host-owned part of Sluice's immutable configuration."""

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, field_validator
from sluice import AppConfig
from sluice.core.config import Settings

from acp_flume import Limits
from examples.insights import Workspace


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
    model: Literal["echo"] | ChatModel
    system_prompt: str = ""
    stream_tokens: bool = True
    limits: Limits = Field(default_factory=Limits)
    insights: Workspace | None = None

    @classmethod
    def parse(cls, app: AppConfig, settings: Settings) -> "Options":
        options = cls.model_validate(_unfreeze(app.extensions))
        if options.model == "echo":
            if not settings.is_development:
                raise ValueError("The echo model is for local development only")
            if options.insights:
                raise ValueError("The insights agent needs a chat model with tool calling")
        expected = {"default", "insights"} if options.insights else {"default"}
        if {agent.name for agent in app.agents} != expected:
            raise ValueError("Configure the default agent and enable agents[].name=insights with extensions.insights")
        return options
