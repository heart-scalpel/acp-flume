"""Exercise the same configuration and application factory as make dev."""

import asyncio
import os
import sys
from pathlib import Path

import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from sluice import load_app_config
from sluice.core.config import Settings

from integration.conftest import gateway_client
from server.app import create_app
from server.check import check
from server.config import Options


@pytest.fixture
def service(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("FLUME_DATABASE_URL", os.environ["FLUME_TEST_DATABASE"])
    return settings.model_copy(update={"app_config_path": "config.example.yaml"})


async def test_default_service_and_redis_shutdown(service: Settings) -> None:
    app = create_app(service)
    async with Redis.from_url(os.environ["FLUME_TEST_REDIS"]) as observer:
        before = await observer.client_list()
        async with gateway_client(app) as client:
            assert (await client.get("/ready")).json() == {"status": "ready"}
            response = await client.post(
                "/api/runs/stream/default",
                json={"platform_input": {"query": "你好"}, "business_input": {}},
            )
            assert response.status_code == 200
            assert "event: agent.finished" in response.text
            row = await client.get(response.headers["content-location"])
            assert row.json()["status"] == "success"
            assert row.json()["output"]["content"] == "[echo] 你好"
            assert len(await observer.client_list()) >= len(before) + 2
        # Keep the app alive so garbage collection cannot mask a missing shutdown.
        for _ in range(100):
            if len(await observer.client_list()) == len(before):
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("Sluice left Redis connections open after lifespan shutdown")


def test_local_preflight_rejects_external_migrations(service: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UVICORN_PORT", "2027")
    monkeypatch.setenv("FLUME_POSTGRES_PORT", "15432")
    monkeypatch.setenv("FLUME_REDIS_PORT", "16379")
    monkeypatch.setenv("FLUME_POSTGRES_PASSWORD", "test-only")
    monkeypatch.setenv("FLUME_DATABASE_URL", "postgresql://flume:test-only@db.example.org:5432/flume")
    assert "echo" in check(service, local=False)
    with pytest.raises(ValueError, match="only migrates"):
        check(service, local=True)
    monkeypatch.setenv("FLUME_DATABASE_URL", "postgresql+asyncpg://flume:test-only@127.0.0.1:15432/flume")
    local = service.model_copy(update={"stream_bridge_redis_url": SecretStr("redis://127.0.0.1:16379/0")})
    assert "test-only" not in check(local, local=True)
    monkeypatch.setenv("UVICORN_PORT", "15432")
    with pytest.raises(ValueError, match="distinct ports"):
        check(local, local=True)


def test_echo_is_development_only(service: Settings) -> None:
    app = load_app_config(service.app_config_path)
    production = service.model_copy(update={"environment": "production"})
    with pytest.raises(ValueError, match="development only"):
        Options.parse(app, production)


@pytest.fixture
def cli_service(service: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    config = Path("examples/cli.yaml").absolute()
    adapters = tmp_path / ".local/acp/node_modules/.bin"
    adapters.mkdir(parents=True)
    for program in (adapters / "codex-acp", adapters / "claude-agent-acp", tmp_path / "agy"):
        program.symlink_to(sys.executable)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("FLUME_CODEX_PATH", sys.executable)
    monkeypatch.setenv("FLUME_CLAUDE_PATH", sys.executable)
    monkeypatch.delenv("FLUME_MODEL_API_KEY", raising=False)
    return service.model_copy(update={"app_config_path": str(config)})


async def test_cli_example_starts_without_a_routing_model(cli_service: Settings, tmp_path: Path) -> None:
    app = load_app_config(cli_service.app_config_path)
    options = Options.parse(app, cli_service)
    assert options.model is None
    assert set(options.acp_agents) == options.direct_agents(app) == {"codex", "claude", "agy"}
    assert all(spec.model is None and spec.reasoning_effort is None for spec in options.acp_agents.values())
    agy = options.acp_agents["agy"]
    assert agy.command == str(tmp_path / "agy")
    assert agy.args == ("acp", "--disable-telemetry") and not agy.env
    assert all(spec.session_mode is None for spec in options.acp_agents.values())
    assert agy.without_project().args == ("acp", "--sandbox", "--disable-telemetry")
    assert {name: spec.without_project().session_mode for name, spec in options.acp_agents.items()} == {
        "codex": "read-only",
        "claude": "plan",
        "agy": "plan",
    }
    assert agy.timeout_seconds < options.limits.tool_timeout
    async with gateway_client(create_app(cli_service)) as client:
        assert (await client.get("/ready")).json() == {"status": "ready"}


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ("model: null", "only named ACP routes"),
        ("model: echo\n  stream_tokens: 'yes'", "stream_tokens"),
        ("model: echo\n  limits: {max_model_calls: 0}", "max_model_calls"),
        ("model: echo\n  unknown: true", "unknown"),
        ("model: echo\n  insights: {project_id: 1, token: $TEST_SECRET}", "tool calling"),
        ("model: {name: local, base_url: 'https://bad:password@test.invalid', api_key: $TEST_SECRET}", "base_url"),
        ("model: {name: local, base_url: 'http://localhost/v1', api_key: $TEST_SECRET}", "agents"),
    ],
)
def test_invalid_configuration_hides_secrets(
    service: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: str, reason: str
) -> None:
    monkeypatch.setenv("TEST_SECRET", "never-log-this")
    path = tmp_path / "config.yaml"
    path.write_text(f"""
agents: [{{name: default}}, {{name: insights}}]
database: {{postgres_url: $FLUME_DATABASE_URL}}
extensions:
  {options}
""")
    with pytest.raises(ValueError, match=reason) as error:
        Options.parse(load_app_config(path), service)
    assert "never-log-this" not in str(error.value)
    assert "bad:password" not in str(error.value)
