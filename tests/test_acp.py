import asyncio
import os
import sys
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool, ToolException
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import SecretStr, ValidationError

from acp_flume import Harness, ToolFinished, ToolStarted
from acp_flume.acp import ACPAgent, build_invoke_acp_agent_tool
from tests.models import Script, call, propose


def peer(*, marker: Path | None = None, timeout: float = 5, mode: str | None = None) -> BaseTool:
    env = {"EXPLICIT": SecretStr("$literal")}
    if marker:
        env["PID_FILE"] = SecretStr(str(marker))
    spec = ACPAgent(
        command=sys.executable,
        args=(str(Path(__file__).with_name("stdio_peer.py").absolute()), "literal argument"),
        description="Work in a temporary directory",
        env=env,
        session_mode=mode,
        timeout_seconds=timeout,
    )
    return build_invoke_acp_agent_tool({"worker": spec})


async def test_acp_isolates_calls_and_collects_only_session_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLUME_TEST_PRIVATE", "must not pass to child")
    tool = peer()
    assert tool.name == "invoke_acp_agent" and set(tool.args) == {"agent", "prompt"}
    assert "worker" in tool.description and "$literal" not in tool.description
    results = await asyncio.gather(*(tool.ainvoke({"agent": "worker", "prompt": p}) for p in ("first", "中文")))
    texts, workspaces = zip(*(r.split("|") for r in results), strict=True)
    assert texts == ("first", "中文")
    assert len(set(workspaces)) == 2
    for workspace in workspaces:
        assert not await asyncio.to_thread(Path(workspace).exists)


async def test_model_cannot_change_the_command_or_target(tmp_path: Path) -> None:
    marker = tmp_path / "pid"
    tool = peer(marker=marker)
    with pytest.raises(ValidationError):
        await tool.ainvoke({"agent": "worker", "prompt": "test", "command": "unexpected"})
    with pytest.raises(ToolException):
        await tool.ainvoke({"agent": "unknown", "prompt": "test"})
    assert not await asyncio.to_thread(marker.exists)


async def test_mode_is_confirmed_before_prompt_and_account_notices_are_private(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    marker = tmp_path / "peer"
    task = {"agent": "worker", "prompt": "go"}
    with pytest.raises(ToolException):
        await peer(marker=marker, mode="plan").ainvoke(task)
    assert marker.read_text().isdigit()
    answer = await peer(marker=marker, mode="read-only").ainvoke(task)
    assert marker.read_text() == "prompt received" and answer.startswith("go|")
    assert "private account" not in answer + caplog.text
    assert "Unhandled error" not in caplog.text
    with pytest.raises(ValidationError):
        await peer().ainvoke({**task, "session_mode": "auto"})


@pytest.mark.parametrize("task", ["exit", "partial", "empty", "large", "rejected", "malformed"])
async def test_incomplete_acp_runs_are_failed_tools(task: str, caplog: pytest.LogCaptureFixture) -> None:
    model = Script(
        responses=[propose(call("invoke_acp_agent", "a", agent="worker", prompt=task)), AIMessage(content="x")]
    )
    events = [e async for e in Harness(model, tools=[peer()]).astream("go")]
    assert isinstance(events[0], ToolStarted)
    assert isinstance(events[1], ToolFinished) and not events[1].success
    assert model.prompts[1][-1].text == "Tool failed."
    assert "sensitive diagnostic" not in caplog.text
    if task == "rejected":
        assert "code=-32603" in caplog.text


@pytest.mark.parametrize(
    "invalid",
    [
        {"command": "flume-missing-executable-for-test"},
        {"args": ("bad\0arg",)},
        {"env": {"INVALID KEY": "sensitive"}},
        {"env": {"TOKEN": "sensitive\0value"}},
        {"timeout_seconds": True},
        {"timeout_seconds": float("inf")},
        {"session_mode": " "},
        {"auto_approve_permissions": True},
    ],
)
def test_reject_invalid_program_settings_without_values(invalid: dict[str, object]) -> None:
    with pytest.raises(ValidationError) as error:
        ACPAgent.model_validate({"command": sys.executable, "description": "test", **invalid})
    assert "sensitive" not in str(error.value)


def test_agent_names_in_the_prompt_must_be_callable() -> None:
    spec = ACPAgent(command=sys.executable, description="test")
    with pytest.raises(ValidationError):
        build_invoke_acp_agent_tool({"worker\nother": spec})


def test_model_receives_the_exact_names_for_its_tool() -> None:
    spec = ACPAgent(command=sys.executable, description="Analysis", session_mode="read-only")
    tool = build_invoke_acp_agent_tool({"codex": spec, "claude": spec})
    properties = convert_to_openai_tool(tool)["function"]["parameters"]["properties"]
    assert properties["agent"]["enum"] == ["codex", "claude"]
    assert set(properties) == {"agent", "prompt"}
    assert "read-only" not in str(properties)


@pytest.mark.parametrize("cancel", [True, False])
async def test_cancel_and_timeout_reap_the_process(tmp_path: Path, cancel: bool) -> None:
    marker = tmp_path / "pid"
    tool = peer(marker=marker, timeout=10 if cancel else 1)
    task = asyncio.create_task(tool.ainvoke({"agent": "worker", "prompt": "sleep"}))

    def child_pid() -> str:
        return marker.read_text() if marker.exists() else ""

    async with asyncio.timeout(5):
        for _ in range(100):
            if recorded := await asyncio.to_thread(child_pid):
                break
            await asyncio.sleep(0.02)
        pid = int(recorded)
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
            await task
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
