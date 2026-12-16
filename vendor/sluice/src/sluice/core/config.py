from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Default config.yaml and .env come from the working directory, whether the
# Gateway runs from this workspace, an editable checkout or an installed wheel.
PROJECT_ROOT = Path.cwd()
DEFAULT_APP_CONFIG_PATH = PROJECT_ROOT / "config.yaml"
_CURRENT_PREFIX = "SLUICE_"


class Settings(BaseSettings):
    """Process-level settings.

    Infrastructure settings are intentionally process-frozen in V1. Restart the
    Gateway after changing them.
    """

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_prefix=_CURRENT_PREFIX,
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = "Sluice"
    environment: str = "development"
    app_config_path: str = str(DEFAULT_APP_CONFIG_PATH)
    # Required: a missing setting must not silently start an unauthenticated Gateway.
    platform_auth_mode: Literal["disabled", "static_bearer"]
    platform_auth_token_current: SecretStr | None = None
    platform_auth_token_previous: SecretStr | None = None
    stream_bridge_redis_url: SecretStr | None = None
    shutdown_timeout_seconds: float = Field(default=10.0, gt=0)

    @property
    def is_development(self) -> bool:
        """Development or test: the only environments that may disable auth or serve API docs."""
        return self.environment.strip().lower() in {"development", "dev", "test"}

    @model_validator(mode="after")
    def validate_platform_auth(self) -> "Settings":
        if self.platform_auth_mode == "disabled":
            if not self.is_development:
                raise ValueError("platform authentication may only be disabled in development or test")
            return self

        current = self.platform_auth_token_current
        if current is None:
            raise ValueError("static bearer authentication requires a current platform token")
        _validate_platform_token(current, label="current")

        previous = self.platform_auth_token_previous
        if previous is not None:
            _validate_platform_token(previous, label="previous")
            if current.get_secret_value() == previous.get_secret_value():
                raise ValueError("current and previous platform tokens must differ")
        return self


def _validate_platform_token(token: SecretStr, *, label: str) -> None:
    value = token.get_secret_value()
    if not value.isascii() or len(value) < 32:
        raise ValueError(f"{label} platform token must contain at least 32 ASCII bytes")
    if not value.isprintable() or any(character.isspace() for character in value):
        raise ValueError(f"{label} platform token must be a printable ASCII string without whitespace")


@lru_cache
def get_settings() -> Settings:
    return Settings()


def settings_from_environment[T: BaseSettings](
    settings_type: type[T], environment: Mapping[str, str],
) -> T:
    """Validate an in-memory source without consulting process env, dotenv or secret files."""
    class InMemorySettings(settings_type):
        @classmethod
        def settings_customise_sources(cls, settings_cls, init_settings, **_sources):
            return (init_settings,)

    prefix = settings_type.model_config.get("env_prefix", "")
    values = {
        name: environment[f"{prefix}{name.upper()}"]
        for name in settings_type.model_fields
        if f"{prefix}{name.upper()}" in environment
    }
    return InMemorySettings(_env_file=None, **values)
