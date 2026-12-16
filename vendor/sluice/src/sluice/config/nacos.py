"""Read-only Nacos configuration transport for Gateway infrastructure."""

import asyncio
import hashlib
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import urlsplit

import httpx
import yaml
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from sluice.config.loader import AppConfigLoadError, validate_app_config
from sluice.config.models import AppConfig
from sluice.core.config import (
    PROJECT_ROOT,
    Settings,
    settings_from_environment,
)

logger = logging.getLogger(__name__)


class NacosConfigError(RuntimeError):
    pass


class NacosUnavailableError(NacosConfigError):
    """A transient transport failure that can be retried during startup."""


class NacosSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_prefix="SLUICE_NACOS_",
        extra="ignore", hide_input_in_errors=True,
    )
    enabled: bool = False
    server_url: str = ""
    namespace: str = ""
    group: str = "sluice"
    data_id: str = "sluice.yaml"
    username: str = ""
    password: SecretStr | None = None
    poll_seconds: float = Field(default=5, ge=1)
    timeout_seconds: float = Field(default=5, gt=0, le=60)
    extra_data_ids: Mapping[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_connection(self):
        if not self.enabled:
            return self
        url = urlsplit(self.server_url)
        if (url.scheme not in {"http", "https"} or not url.hostname
                or url.username or url.password or url.query or url.fragment):
            raise ValueError("Nacos server_url must be an HTTP(S) URL without credentials or query")
        if not self.group.strip() or not self.data_id.strip():
            raise ValueError("Nacos group and data_id are required")
        if bool(self.username) != bool(self.password and self.password.get_secret_value()):
            raise ValueError("Nacos username and password must be supplied together")
        if any(not str(name).strip() or not str(data_id).strip() for name, data_id in self.extra_data_ids.items()):
            raise ValueError("Nacos extra_data_ids names and data IDs must be non-empty")
        return self


@dataclass(frozen=True, repr=False)
class ConfigDocument:
    content: str
    revision: str
    extra_documents: Mapping[str, str] = MappingProxyType({})

    def __post_init__(self) -> None:
        object.__setattr__(self, "extra_documents", MappingProxyType(dict(self.extra_documents)))


class NacosConfigClient:
    def __init__(self, settings: NacosSettings, client: httpx.AsyncClient):
        self.settings = settings
        self.client = client
        self._token = ""
        self._token_deadline = 0.0

    async def fetch_initial(self) -> ConfigDocument:
        """Allow bounded startup retries for transient transport failures."""
        for delay in (1, 2):
            try:
                return await self.fetch_snapshot()
            except NacosUnavailableError:
                logger.warning("Nacos unavailable during startup; retrying in %ss", delay)
            await asyncio.sleep(delay)
        return await self.fetch_snapshot()

    async def fetch(self) -> ConfigDocument:
        """Fetch an uncached document without logging response bodies or credentials."""
        return await self._fetch_data(self.settings.data_id)

    async def _fetch_data(self, data_id: str) -> ConfigDocument:
        """Fetch one Nacos document without logging response bodies or credentials."""
        try:
            async with asyncio.timeout(self.settings.timeout_seconds):
                for attempt in range(2):
                    headers = await self._headers()
                    response = await self.client.get(
                        f"{self.settings.server_url.rstrip('/')}/v3/client/cs/config",
                        params={
                            "namespaceId": self.settings.namespace,
                            "groupName": self.settings.group,
                            "dataId": data_id,
                        },
                        headers=headers,
                    )
                    if response.status_code in {401, 403} and self.settings.username and attempt == 0:
                        self._token = ""
                        continue
                    response.raise_for_status()
                    payload = response.json()
                    if payload.get("code") != 0:
                        raise NacosConfigError("Nacos rejected the configuration request")
                    content = payload["data"]["content"]
                    if not isinstance(content, str) or not content.strip():
                        raise NacosConfigError("Nacos configuration is empty")
                    return ConfigDocument(content, hashlib.sha256(content.encode()).hexdigest())
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError, TimeoutError):
            raise NacosUnavailableError("Unable to fetch Nacos configuration") from None
        except httpx.HTTPStatusError as error:
            if error.response.status_code in {408, 429, 500, 502, 503, 504}:
                raise NacosUnavailableError("Unable to fetch Nacos configuration") from None
            raise NacosConfigError("Unable to fetch Nacos configuration") from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            raise NacosConfigError("Unable to fetch Nacos configuration") from None

    async def fetch_snapshot(self) -> ConfigDocument:
        """Fetch the main document and all configured documents atomically."""
        main = await self.fetch()
        if not self.settings.extra_data_ids:
            return main
        names = tuple(self.settings.extra_data_ids.items())
        documents = await asyncio.gather(*(self._fetch_data(data_id) for _, data_id in names))
        extras = {name: document.content for (name, _), document in zip(names, documents, strict=True)}
        digest = hashlib.sha256()
        digest.update(main.content.encode())
        for name in sorted(extras):
            digest.update(name.encode())
            digest.update(b"\0")
            digest.update(extras[name].encode())
        return ConfigDocument(main.content, digest.hexdigest(), MappingProxyType(extras))

    async def _headers(self) -> dict[str, str]:
        if not self.settings.username:
            return {}
        if not self._token or time.monotonic() >= self._token_deadline:
            response = await self.client.post(
                f"{self.settings.server_url.rstrip('/')}/v3/auth/user/login",
                data={
                    "username": self.settings.username,
                    "password": self.settings.password.get_secret_value(),
                },
            )
            response.raise_for_status()
            payload = response.json()
            token = payload["accessToken"]
            if not isinstance(token, str) or not token:
                raise NacosConfigError("Nacos authentication returned no token")
            self._token = token
            self._token_deadline = time.monotonic() + max(1, float(payload["tokenTtl"]) - 30)
        return {"Authorization": f"Bearer {self._token}"}


@dataclass(frozen=True, repr=False)
class NacosConfiguration:
    app: AppConfig
    settings: Settings
    environment: Mapping[str, str]
    extra_documents: Mapping[str, str] = MappingProxyType({})
    revision: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "environment", MappingProxyType(dict(self.environment)))
        object.__setattr__(self, "extra_documents", MappingProxyType(dict(self.extra_documents)))


ConfigurationSnapshot = NacosConfiguration
ConfigSnapshot = NacosConfiguration


def parse_nacos_config(
    content: str,
    *,
    extra_documents: Mapping[str, str] | None = None,
    revision: str = "",
) -> NacosConfiguration:
    """Resolve one complete Nacos revision without mutating process environment."""
    try:
        raw = yaml.safe_load(content)
        if not isinstance(raw, dict):
            raise ValueError
        raw = dict(raw)
        values = raw.pop("env", {})
        if not isinstance(values, dict) or any(
            not isinstance(key, str) or not isinstance(value, (str, int, float, bool))
            for key, value in values.items()
        ):
            raise ValueError
        environment = {
            key: str(value).lower() if isinstance(value, bool) else str(value)
            for key, value in values.items()
        }
        settings = settings_from_environment(Settings, environment)
        config = validate_app_config(raw, source="Nacos", environment=environment)
    except (yaml.YAMLError, ValueError, AppConfigLoadError):
        raise NacosConfigError("Invalid Nacos configuration; check env and application YAML") from None
    return NacosConfiguration(
        config,
        settings,
        MappingProxyType(environment),
        MappingProxyType(dict(extra_documents or {})),
        revision,
    )
