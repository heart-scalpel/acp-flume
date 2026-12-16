"""Isolated Sluice runtime shared by the integration and live checks."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sluice import create_app
from sluice.core.config import Settings
from sluice.migrations import upgrade

from acp_flume import Harness
from acp_flume.sluice import agent_factory

HEADERS = {"traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"}


@pytest.fixture(scope="module")
def settings(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    config: Path = tmp_path_factory.mktemp("gateway") / "config.yaml"
    config.write_text("""
agents: [{name: default}, {name: timed, timeout_seconds: 0.75}]
deployment: {mode: single_instance}
database: {postgres_url: $FLUME_TEST_DATABASE}
logging: {level: WARNING}
""")
    upgrade(os.environ["FLUME_TEST_DATABASE"])
    return Settings(
        environment="test",
        app_config_path=str(config),
        platform_auth_mode="disabled",
        stream_bridge_redis_url=SecretStr(os.environ["FLUME_TEST_REDIS"]),
    )


@asynccontextmanager
async def gateway(settings: Settings, agent: Harness) -> AsyncIterator[AsyncClient]:
    factory = agent_factory(agent)
    app = create_app(settings, agent_factories={"default": factory, "timed": factory})
    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", headers=HEADERS) as client,
        ):
            yield client
    finally:
        # Sluice 0.1 creates two explicit Redis pools. The clients don't own those
        # pools, so close the test sockets after shutdown, before the loop exits.
        if bridge := getattr(app.state, "stream_bridge", None):
            await bridge._redis.connection_pool.aclose()
            await bridge._subscription_redis.connection_pool.aclose()
