"""Check the delegation policy with a scripted model and a real ACP child."""

import sys
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import ToolException
from sluice import load_app_config
from sluice.core.config import Settings

from acp_flume import ModelError, Result, ToolFinished, ToolStarted, Turn
from server.cli import invoke
from server.config import Options
from server.delegation import delegator
from tests.models import Script, call, propose


@pytest.fixture
def options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Options:
    monkeypatch.setenv("ACP_PYTHON", sys.executable)
    monkeypatch.setenv("ACP_PEER", str(Path("tests/stdio_peer.py").absolute()))
    monkeypatch.setenv("ACP_VALUE", "$literal")
    config = tmp_path / "config.yaml"
    config.write_text("""
agents: [{name: default}, {name: acp, route: delegate}]
database: {postgres_url: $FLUME_TEST_DATABASE}
extensions:
  model: {name: local, base_url: 'http://127.0.0.1:8000/v1', api_key: local}
  acp_agents:
    helper:
      command: $ACP_PYTHON
      args: [$ACP_PEER, 'literal argument']
      description: Test ACP delegation
      env: {EXPLICIT: $ACP_VALUE}
      session_mode: read-only
      timeout_seconds: 5
""")
    return Options.parse(load_app_config(config), settings)


async def test_direct_cli_uses_the_same_registry_without_a_routing_model(options: Options) -> None:
    assert (await invoke(options, "helper", "exact text")).startswith("exact text|")
    with pytest.raises(ToolException, match="Unknown ACP agent"):
        await invoke(options, "not-configured", "exact text")


async def test_delegate_returns_only_complete_external_answer(options: Options) -> None:
    proposal = propose(call("invoke_acp_agent", "a", agent="helper", prompt="work"))
    model = Script(responses=[proposal])
    events = [event async for event in delegator(model, options).astream("go")]
    assert isinstance(events[0], ToolStarted)
    assert isinstance(events[1], ToolFinished) and events[1].success
    result = events[-1]
    assert isinstance(result, Result) and result.content.startswith("work|")
    assert result.stop_reason == "direct" and result.usage.tool_calls == result.usage.model_calls == 1
    assert model.bindings == [["invoke_acp_agent"]]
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
    ("change", "reason"),
    [
        ("missing-agent", "requires extensions.acp_agents"),
        ("no-tools", "needs a tool call"),
        ("too-few-calls", "reserved final model call"),
        ("echo", "need a chat model"),
    ],
)
def test_acp_route_requires_a_usable_tool(
    change: str, reason: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    monkeypatch.setenv("ACP_PYTHON", sys.executable)
    monkeypatch.setenv("TEST_SECRET", "never-log-this")
    model = "echo" if change == "echo" else "{name: local, base_url: 'http://localhost/v1', api_key: $TEST_SECRET}"
    agent = "{}" if change == "missing-agent" else "{helper: {command: $ACP_PYTHON, description: Test}}"
    config = tmp_path / "config.yaml"
    config.write_text(f"""
agents: [{{name: default}}, {{name: acp}}]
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
