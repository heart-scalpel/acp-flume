"""Check the delegation policy with a scripted model and a real ACP child."""

import json
import sys
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import ToolException
from sluice import load_app_config
from sluice.core.config import Settings

from acp_flume import ModelError, Result, ToolFinished, ToolStarted, Turn
from integration.conftest import gateway_client
from server import cli
from server.app import create_app
from server.config import Options
from server.delegation import DirectAgent, delegator
from tests.models import Script, call, propose


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Settings:
    monkeypatch.setenv("ACP_PYTHON", sys.executable)
    monkeypatch.setenv("ACP_PEER", str(Path("tests/stdio_peer.py").absolute()))
    monkeypatch.setenv("ACP_VALUE", "$literal")
    config = tmp_path / "config.yaml"
    config.write_text("""
agents: [{name: default}, {name: acp, route: delegate}, {name: helper, route: direct}]
database: {postgres_url: $FLUME_TEST_DATABASE}
extensions:
  model: {name: local, base_url: 'http://127.0.0.1:1/v1', api_key: local}
  acp_agents:
    helper:
      command: $ACP_PYTHON
      args: [$ACP_PEER, 'literal argument']
      description: Test ACP delegation
      env: {EXPLICIT: $ACP_VALUE, EFFORT_ID: effort}
      session_mode: read-only
      model: plus
      reasoning_effort: high
      timeout_seconds: 5
""")
    return settings.model_copy(update={"app_config_path": str(config)})


@pytest.fixture
def options(service: Settings) -> Options:
    return Options.parse(load_app_config(service.app_config_path), service)


async def test_direct_cli_uses_the_same_registry_without_a_routing_model(options: Options) -> None:
    assert (await DirectAgent(options, "helper").invoke("exact text")).startswith("exact text|")
    with pytest.raises(ToolException, match="Unknown ACP agent"):
        DirectAgent(options, "not-configured")


def test_cli_previews_live_options_without_overriding_the_host(
    service: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: service)
    monkeypatch.setattr(sys, "argv", ["cli", "helper", "--list-models", "--model", "base"])
    cli.main()
    choices = json.loads(capsys.readouterr().out)
    assert choices["model"]["current"] == "base"
    assert choices["reasoning_effort"]["options"] == {"low": "Low"}
    monkeypatch.setattr(sys, "argv", ["cli", "helper", "settings"])
    cli.main()
    assert capsys.readouterr().out.startswith("read-only/plus/high|")


async def test_fixed_route_preserves_query_and_ignores_payload_target(service: Settings) -> None:
    prompt = "  中文\nexact text  "
    async with gateway_client(create_app(service)) as client:
        response = await client.post(
            "/api/runs/stream/direct",
            json={"platform_input": {"query": prompt}, "business_input": {"agent": "other", "prompt": "ignored"}},
        )
        assert response.status_code == 200 and "event: tool.result" in response.text
        row = (await client.get(response.headers["content-location"])).json()
        assert row["status"] == "success"
        output = row["output"]
        assert output["content"].startswith(prompt + "|")
        assert output["stop_reason"] == "direct"
        assert output["usage"]["model_calls"] == 0 and output["usage"]["tool_calls"] == 1
        selected = await client.post(
            "/api/runs/wait/direct",
            json={
                "platform_input": {"query": "settings"},
                "business_input": {"model": "base", "reasoning_effort": "low"},
            },
        )
        assert selected.json()["output"]["content"].startswith("read-only/plus/high|")
        failed = await client.post(
            "/api/runs/wait/direct", json={"platform_input": {"query": "partial"}, "business_input": {}}
        )
        assert failed.json()["status"] == "error" and failed.json()["output"] is None


async def test_fixed_route_cannot_bypass_tool_allowlist(options: Options) -> None:
    turn = Turn(query="go", allowed_tools=frozenset())
    with pytest.raises(ModelError, match="Unavailable ACP tool"):
        await anext(DirectAgent(options, "helper").astream(turn))


async def test_delegate_returns_only_complete_external_answer(options: Options) -> None:
    proposal = propose(call("invoke_acp_agent", "a", agent="helper", prompt="settings"))
    model = Script(responses=[proposal])
    events = [event async for event in delegator(model, options).astream("go")]
    assert isinstance(events[0], ToolStarted)
    assert isinstance(events[1], ToolFinished) and events[1].success
    result = events[-1]
    assert isinstance(result, Result) and result.content.startswith("read-only/plus/high|")
    assert result.stop_reason == "direct" and result.usage.tool_calls == result.usage.model_calls == 1
    assert model.bindings == [["invoke_acp_agent"]]
    assert "helper: Test ACP delegation" in model.prompts[0][0].text
    assert "$literal" not in model.prompts[0][0].text
    assert "$literal" not in repr(options)


@pytest.mark.parametrize(
    "proposal",
    [
        AIMessage(content="I invoked the agent"),
        propose(call("invoke_acp_agent", "a", agent="helper", prompt="partial")),
        propose(call("invoke_acp_agent", "b", agent="unknown", prompt="work")),
    ],
)
async def test_delegate_never_substitutes_prose_for_a_missing_result(options: Options, proposal: AIMessage) -> None:
    model = Script(responses=[proposal])
    with pytest.raises(ModelError):
        await delegator(model, options).ainvoke("go")
    assert len(model.prompts) == 1


async def test_delegation_respects_the_existing_tool_allowlist(options: Options) -> None:
    model = Script(responses=[propose(call("invoke_acp_agent", "a", agent="helper", prompt="work"))])
    with pytest.raises(ModelError, match="unavailable tool"):
        await delegator(model, options).ainvoke(Turn(query="go", allowed_tools=frozenset()))


@pytest.mark.parametrize(
    ("route", "change", "reason"),
    [
        ("acp", "missing-agent", "requires extensions.acp_agents"),
        ("acp", "no-tools", "needs a tool call"),
        ("acp", "too-few-calls", "reserved final model call"),
        ("acp", "echo", "need a chat model"),
        ("helper", "missing-agent", "Expected agents named default"),
        ("helper", "no-tools", "Direct ACP routes require a tool call"),
    ],
)
def test_acp_route_requires_a_usable_tool(
    route: str, change: str, reason: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    monkeypatch.setenv("ACP_PYTHON", sys.executable)
    monkeypatch.setenv("TEST_SECRET", "never-log-this")
    model = "echo" if change == "echo" else "{name: local, base_url: 'http://localhost/v1', api_key: $TEST_SECRET}"
    agent = "{}" if change == "missing-agent" else "{helper: {command: $ACP_PYTHON, description: Test}}"
    config = tmp_path / "config.yaml"
    config.write_text(f"""
agents: [{{name: default}}, {{name: {route}}}]
database: {{postgres_url: $FLUME_TEST_DATABASE}}
extensions:
  model: {model}
  acp_agents: {agent}
  limits:
    max_tool_calls: {0 if change == "no-tools" else 1}
    max_model_calls: {1 if change == "too-few-calls" else 2}
""")
    with pytest.raises(ValueError, match=reason) as error:
        Options.parse(load_app_config(config), settings)
    assert "never-log-this" not in str(error.value)
