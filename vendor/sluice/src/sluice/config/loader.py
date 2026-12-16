import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from sluice.config.models import AppConfig


class AppConfigLoadError(RuntimeError):
    pass


def load_app_config(path: str | Path) -> AppConfig:
    resolved_path = Path(path).expanduser().resolve()
    try:
        with resolved_path.open(encoding="utf-8") as config_file:
            raw = yaml.safe_load(config_file) or {}
    except (OSError, yaml.YAMLError):
        raise AppConfigLoadError(f"Unable to load app config from {resolved_path}") from None
    return validate_app_config(raw, source=str(resolved_path))


def validate_app_config(
    raw: Any, *, source: str, environment: Mapping[str, str] | None = None,
) -> AppConfig:
    if not isinstance(raw, dict):
        raise AppConfigLoadError(f"App config root must be a mapping: {source}")
    try:
        return AppConfig.model_validate(_resolve_environment(raw, os.environ if environment is None else environment))
    except ValidationError as exc:
        # Never format the raw Pydantic input (which may contain DSNs/API keys).
        errors = exc.errors(include_input=False, include_context=False, include_url=False)
        summary = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in errors)
        raise AppConfigLoadError(f"Invalid app config at {source}: {summary}") from None
    except ValueError as exc:
        raise AppConfigLoadError(f"Invalid app config at {source}: {exc}") from None


def _resolve_environment(value: Any, environment: Mapping[str, str]) -> Any:
    """Resolve exact `$ENV_VAR` values recursively."""

    if isinstance(value, str) and value.startswith("$"):
        variable_name = value[1:]
        if not variable_name:
            return value
        resolved = environment.get(variable_name)
        if resolved is None:
            raise ValueError(f"Environment variable {variable_name} is required by app config")
        return resolved
    if isinstance(value, dict):
        return {key: _resolve_environment(item, environment) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_environment(item, environment) for item in value]
    return value
