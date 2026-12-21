"""Real ACP stdio traffic, scoped sleep prevention and bounded per-task progress."""

import asyncio
import concurrent.futures
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from acp import schema as rpc

from acp_flume import Limits, activity
from acp_flume.acp import build_invoke_acp_agent_tool, open_conversation
from acp_flume.activity import ACPTimeout, working
from server.config import Options
from server.delegation import DirectAgent
from server.desk.conversations import Conversations
from server.desk.failures import acp_problem, interruption
from server.desk.models import Ask, uid
from server.desk.projects import Projects
from tests.desk_server import local_codex
from tests.test_acp import agent
from tests.test_desk import result, serve, start


def assert_released() -> None:
    assert activity._sleep.process is None and activity._sleep.users == 0


async def test_activity_shares_one_assertion_and_releases_on_cancellation() -> None:
    started = asyncio.Event()

    async def nested() -> None:
        async with working(15):
            started.set()
            await asyncio.Event().wait()

    async with working(15):
        process = activity._sleep.process
        if sys.platform == "darwin":
            assert process is not None and process.poll() is None
            assert process.args == ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]
        else:
            assert process is None
        task = asyncio.create_task(nested())
        await started.wait()
        assert activity._sleep.process is process
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert activity._sleep.process is process
        if process:
            assert process.poll() is None
    assert_released()
    if process:
        assert process.poll() is not None


@pytest.mark.parametrize("maximum", [float("inf"), float("nan"), 0, -1])
def test_invalid_execution_limits_fail_before_start(maximum: float) -> None:
    with pytest.raises(ValueError):
        build_invoke_acp_agent_tool({"agy": agent()}, max_seconds=maximum)
    assert_released()


async def test_non_mac_and_missing_helper_keep_the_task_usable(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("private path")

    monkeypatch.setattr(subprocess, "Popen", missing)
    monkeypatch.setattr(sys, "platform", "linux")
    async with working(3):
        assert activity._sleep.users == 0
    assert not caplog.records
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(activity, "_sleep_time", lambda: 0.0)
    async with working(3):
        assert activity._sleep.users == 1
    assert activity._sleep.users == 0 and "Cannot prevent idle sleep" in caplog.text
    assert "private path" not in caplog.text


async def test_sleep_evidence_is_distinct_from_stall_and_only_for_this_task(monkeypatch: pytest.MonkeyPatch) -> None:
    readings = iter([10.0, 42.0, 42.0, 42.0])
    monkeypatch.setattr(activity, "_sleep_time", lambda: next(readings))
    for slept in (True, False):
        with pytest.raises(ACPTimeout) as expired:
            async with working(0.08) as progress:
                progress()
                await asyncio.Event().wait()
        assert expired.value.reason == "idle" and expired.value.slept is slept
        assert ("Mac 休眠" in acp_problem(expired.value).failure.message) is slept
        assert_released()


async def test_double_cancellation_releases_even_if_executor_is_blocked() -> None:
    loop = asyncio.get_running_loop()
    loop.set_default_executor(concurrent.futures.ThreadPoolExecutor(1))
    gate = threading.Event()
    occupied = loop.run_in_executor(None, gate.wait, 5)
    started = asyncio.Event()

    async def run() -> None:
        async with working(5):
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(run())
    try:
        await started.wait()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert_released()
    finally:
        gate.set()
        await occupied


async def test_cold_start_timeout_precedes_dispatch_and_direct_limit_includes_execution() -> None:
    stalled = agent(timeout=0.5).model_copy(
        update={"args": ("-c", "import sys,time; sys.stdin.readline(); time.sleep(8)")}
    )
    pool = Conversations(Options(acp_agents={"agy": stalled}), {}, Projects(2028))
    request = Ask(id=uid(), agent="agy", question="cold", source_thread=uid(), project="a" * 64)
    parts: list[str] = []
    try:
        with pytest.raises(ACPTimeout) as cold:
            await pool.discuss("agy", request.question, parts.append)
        assert cold.value.reason == "startup" and not parts
        assert "可能已有改动" not in interruption(request, acp_problem(cold.value))
    finally:
        await pool.close()
    options = Options(acp_agents={"agy": agent(timeout=1)}, limits=Limits(tool_timeout=1.3))
    with pytest.raises(ACPTimeout) as capped:
        await DirectAgent(options, "agy").invoke("progress-message")
    assert capped.value.reason == "limit"
    assert "可能已有改动" in interruption(request, acp_problem(capped.value))
    assert_released()


@pytest.mark.parametrize("kind", ["message", "thought", "tool", "output"])
async def test_in_session_progress_extends_a_direct_task_but_stays_private(kind: str) -> None:
    tool = build_invoke_acp_agent_tool({"agy": agent(timeout=1)})
    answer = await tool.ainvoke({"agent": "agy", "prompt": f"progress-{kind}"})
    prefix = "part" * 6 if kind == "message" else ""
    assert answer.split("|", 1)[0] == f"{prefix}progress-{kind}"
    assert activity._sleep.users == 0


async def test_heartbeats_do_not_renew_and_real_progress_has_a_hard_cap(tmp_path: Path) -> None:
    options = Options(acp_agents={"agy": agent(timeout=1)}, limits=Limits(tool_timeout=1.35))
    async with serve(tmp_path, options) as client:
        for prompt, expected in (("progress-noise", "进展超时"), ("progress-message", "总时限")):
            turn = await result(client, await start(client, prompt, agent="agy"))
            assert turn.status == "failed" and expected in (turn.error or "")
            assert not turn.answer and not turn.deliveries and activity._sleep.users == 0


async def test_waiting_for_a_slot_and_idle_session_do_not_keep_the_mac_awake() -> None:
    pool = Conversations(Options(acp_agents={"agy": agent(timeout=1)}), {}, Projects(2028))
    try:
        async with pool.slots["agy"]:
            with pytest.raises(ACPTimeout) as expired:
                await pool.run("agy", uid(), "wait", "wait", print)
            assert expired.value.reason == "queue" and not activity._sleep.users
        parts: list[str] = []
        answer = await pool.run("agy", uid(), "ask", "ask", parts.append)
        assert "".join(parts) == answer and pool.idle and not activity._sleep.users
    finally:
        await pool.close()


@pytest.mark.parametrize(
    ("prompt", "detail"),
    [
        ("auth-required", "身份验证"),
        ("network-error", "网络连接失败"),
        ("network-conflict", "网络连接失败"),
        ("permission-conflict", "未获得操作权限"),
        ("exit", "连接已中断"),
        ("permission-cancel", "未获得操作权限"),
        ("rejected", "助手调用失败"),
        ("partial", "未收到完整回复"),
    ],
)
async def test_only_explicit_auth_error_suggests_login(
    tmp_path: Path, prompt: str, detail: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with serve(tmp_path) as client:
        turn = await result(client, await start(client, prompt))
        assert turn.status == "failed" and turn.error and detail in turn.error
        assert ("登录" in turn.error) == (prompt == "auth-required")
        assert "sensitive diagnostic" not in turn.error + caplog.text
        assert "private account" not in turn.error + caplog.text
        assert not turn.answer and not activity._sleep.users


@pytest.mark.parametrize("end", ["completed", "closed", "edited"])
async def test_bound_codex_holds_only_its_running_turn_and_releases_on_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    async with local_codex(tmp_path).connect() as rpc:
        chat = await rpc.create("discussion", None)
        key = uid()
        await rpc.enqueue(chat.id, key, "synthesize")
        assert_released()
        record = tmp_path / f"{chat.id}.jsonl"
        finished = record.read_text()
        turn = json.loads(finished)
        turn.update(status="inProgress", completedAt=None)
        turn["items"] = turn["items"][:1]
        turn["items"][0]["clientId"] = uid()
        record.write_text(json.dumps(turn))
        assert (await rpc.history(chat.id))[0].status == "running"
        assert_released()
        turn["items"][0]["clientId"] = key
        if end == "edited":
            turn["items"][0]["content"][0]["text"] = "desktop edit"
        record.write_text(json.dumps(turn))
        if end == "edited":
            assert (await rpc.history(chat.id))[0].status == "running"
            assert_released()
            return
        async with working(5):
            for _ in range(2):
                assert (await rpc.history(chat.id))[0].status == "running"
                if sys.platform == "darwin":
                    assert activity._sleep.users == 2
        if end == "completed":
            record.write_text(finished)
            assert (await rpc.history(chat.id))[0].status == "completed"
            assert_released()
    assert_released()


async def test_permanent_permission_is_rejected_even_if_callback_selects_it() -> None:
    class BadSelection:
        async def permission(self, request: rpc.RequestPermissionRequest) -> rpc.RequestPermissionResponse:
            return rpc.RequestPermissionResponse(outcome=rpc.AllowedOutcome(outcome="selected", option_id="always"))

        def tool(self, update: rpc.ToolCallStart | rpc.ToolCallProgress) -> None:
            pytest.fail("No tool execution expected")

    async with open_conversation(agent()) as session:
        answer = await session.prompt("permanent", interaction=BadSelection())
        assert answer.startswith("permanent|")
