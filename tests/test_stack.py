"""Desktop bridge contracts, authorization, and uncertain delivery across a real socket disconnect."""

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from pydantic import SecretStr, TypeAdapter, ValidationError

from server.config import Options
from server.desk.models import Agent, Ask, ModelState, Problem, Return, Threads, uid
from server.desk.service import Desk
from server.desk.store import Store
from server.stack import manage
from server.stack import protocol as wire
from server.stack.bridge import Bridge
from server.stack.config import PublicConfig, Route
from server.stack.desk import RemoteDesktop, RemoteReviewers
from server.stack.worker import Worker
from tests.codex_peer import ORIGIN, OTHER
from tests.desk_server import local_codex, peers

SPEC = PublicConfig(
    port=21228,
    default="claude",
    routes=[Route(agent=Agent(name="claude", mode="plan", model=None), route="claude", timeout=30, concurrency=1)],
)


@pytest.fixture
def local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    return tmp_path


@asynccontextmanager
async def linked(
    local: Path, service: wire.Service = "desk", spec: PublicConfig = SPEC, options: Options | None = None
) -> AsyncIterator[Bridge]:
    worker = Worker(options or peers(), spec, local_codex(local), local, service)
    bridge = Bridge(spec.hello(service), acp_timeout=spec.acp_timeout)
    async with asyncio.timeout(10), bridge.listen("sock"):
        reader, writer = await asyncio.open_unix_connection("sock")
        task = asyncio.create_task(worker.serve(reader, writer))
        try:
            await bridge.ready.wait()
            yield bridge
        finally:
            writer.close()
            await writer.wait_closed()
            await task


async def test_timeout_across_bridge_preserves_failure_and_does_not_replay(local: Path) -> None:
    opts = peers()
    opts.acp_agents["claude"] = opts.acp_agents["claude"].model_copy(update={"timeout_seconds": 1.0})
    async with linked(local, options=opts) as bridge:
        pool = RemoteReviewers(bridge)
        stream: list[str] = []
        with pytest.raises(Problem) as failure:
            await pool.discuss("claude", "sleep", stream.append)
        assert failure.value.status == 504 and failure.value.failure.code == "acp_idle_timeout"
        assert "登录" not in str(failure.value) and stream == ["working"]
        assert bridge.ready.is_set() and not bridge.pending
        assert (await pool.discuss("claude", "progress-tool", stream.append)).startswith("progress-tool|")
        with pytest.raises(Problem) as auth:
            await pool.discuss("claude", "auth-required", stream.append)
        assert auth.value.status == 401 and auth.value.failure.code == "acp_auth"


def test_wire_rejects_commands_paths_and_extra_fields() -> None:
    for payload in [
        {"op": "exec", "command": "invalid"},
        {"op": "history", "channel": uid(), "thread": "../foreign", "after": None},
        {"op": "direct", "agent": "claude", "question": "test", "env": {}},
        {"op": "inject", "channel": uid(), "thread": uid(), "text": "test", "role": "user"},
    ]:
        with pytest.raises(ValidationError):
            wire.Call.model_validate({"action": payload})


async def test_gateway_cannot_read_threads_or_dispatch_to_disabled_agents(local: Path) -> None:
    async with linked(local, "gateway") as bridge:
        with pytest.raises(Problem) as denied:
            await bridge.call(wire.Search(query="", cursor=None), TypeAdapter(Threads))
        assert denied.value.status == 403
        with pytest.raises(Problem) as disabled:
            await bridge.call(wire.Direct(agent="agy", question="test"), TypeAdapter(str))
        assert disabled.value.status == 403
        answer = await bridge.call(wire.Direct(agent="claude", question="allowed"), TypeAdapter(str))
        assert answer.startswith("allowed|")


async def test_discussion_requires_host_binding_and_reuses_one_native_session(local: Path) -> None:
    async with linked(local) as bridge:
        desktop = RemoteDesktop(bridge, SPEC.port)
        async with desktop.connect() as channel:
            with pytest.raises(Problem) as denied:
                await channel.history(OTHER)
            assert denied.value.status == 403
            created = await channel.create("Docker", ORIGIN)
            await channel.rename(created)
        async with desktop.connect() as resumed:
            assert await resumed.resume(created.id)
            await resumed.inject(created.id, "quiet")
            assert not await resumed.history(created.id)
        pool = RemoteReviewers(bridge)
        session = uid()
        stream: list[str] = []
        first = await pool.run("claude", session, "one", "with history", stream.append)
        assert first == "".join(stream) and first.startswith("with history|")
        assert first == await pool.run("claude", session, "recall", "different", stream.append)


async def test_model_inspection_and_actual_settings_cross_the_bridge(local: Path) -> None:
    route = Route(agent=Agent(name="agy", mode=None, model=None), route="agy", timeout=30, concurrency=1)
    spec = SPEC.model_copy(update={"routes": [*SPEC.routes, route]})
    async with linked(local, spec=spec) as bridge:
        pool = RemoteReviewers(bridge)
        assert (await pool.inspect("claude")).locked
        fast, balanced, deep = (await pool.inspect("agy")).choices
        reports: list[ModelState] = []
        session = uid()
        stream: list[str] = []
        answer = await pool.run(
            "agy", session, "settings", "settings", stream.append, preset=fast, report=reports.append
        )
        assert answer.startswith("/gemini-4-hydrogen/low|")
        await pool.run("agy", session, "next", "history", stream.append, preset=balanced, report=reports.append)
        await pool.discuss("agy", "settings", stream.append, preset=deep, report=reports.append)
        assert [r.level for r in reports] == ["fast", "balanced", "deep"]
        with pytest.raises(Problem, match="不可用"):
            await pool.discuss("claude", "settings", stream.append, preset=deep)
        with pytest.raises(Problem, match="不可用"):
            await pool.discuss("agy", "settings", stream.append, preset=deep.model_copy(update={"model": "override"}))


async def test_disconnect_after_dispatch_is_unknown_and_never_replayed(local: Path) -> None:
    bridge = Bridge(SPEC.hello("desk"))
    async with asyncio.timeout(10), bridge.listen("sock"):
        desk = Desk(
            Store(local / "state.db"), [SPEC.routes[0].agent], RemoteReviewers(bridge), RemoteDesktop(bridge, SPEC.port)
        )
        bridge.changed = desk.notify
        events = desk.events(bridge.ready.is_set)
        try:
            assert "offline" in await anext(events)
            assert "data: update" in await anext(events)
            reader, writer = await asyncio.open_unix_connection("sock")
            try:
                writer.write(wire.encode(bridge.hello))
                assert await reader.readline() == wire.encode(bridge.hello)
                assert "online" in await anext(events)
                ask = Ask(id=uid(), agent="claude", question="test", target="web")
                turn = desk.store.start(ask)
                desk.save(turn.model_copy(update={"status": "completed", "answer": "ok"}))
                desk.transfer(ask.id, Return(id=uid(), target="new"))
                assert isinstance(wire.Call.model_validate_json(await reader.readline()).action, wire.Deliver)
            finally:
                writer.close()
                await writer.wait_closed()
            saved = await desk.result(ask.id, wait=True)
            assert saved.deliveries[0].status == "unknown" and not bridge.ready.is_set()
            assert not bridge.pending
            with pytest.raises(Problem) as duplicate:
                desk.transfer(ask.id, Return(id=uid(), target="new"))
            assert duplicate.value.failure.code == "already_sent"
            second, link = await asyncio.open_unix_connection("sock")
            try:
                link.write(wire.encode(bridge.hello))
                assert await second.readline() == wire.encode(bridge.hello)
                search = asyncio.create_task(desk.codex.list_threads("", None))
                request = wire.Call.model_validate_json(await second.readline())
                assert isinstance(request.action, wire.Search)
                data = wire.Done(value=Threads(items=[], cursor=None))
                link.write(wire.encode(wire.Reply(id=request.id, body=data)))
                assert not (await search).items
            finally:
                link.close()
                await link.wait_closed()
        finally:
            await events.aclose()
            await desk.close()


async def test_shutdown_after_enqueue_before_first_receipt_blocks_manual_retry(local: Path) -> None:
    bridge = Bridge(SPEC.hello("desk"))
    worker = Worker(peers(), SPEC, local_codex(local), local, "desk")
    db = local / "state.db"
    desktop = RemoteDesktop(bridge, SPEC.port)
    ask = Ask(id=uid(), agent="claude", question="test", target="web")
    delivery = Return(id=uid(), target=OTHER)
    async with asyncio.timeout(10), bridge.listen("sock"):
        desk = Desk(Store(db), [SPEC.routes[0].agent], RemoteReviewers(bridge), desktop)
        reader, writer = await asyncio.open_unix_connection("sock")
        try:
            writer.write(wire.encode(bridge.hello))
            assert await reader.readline() == wire.encode(bridge.hello)
            desk.save(desk.store.start(ask).model_copy(update={"status": "completed", "answer": "ok"}))
            desk.transfer(ask.id, delivery)
            call = wire.Call.model_validate_json(await reader.readline())
            # The host has queued the message but the relay has not flushed either receipt.
            held: list[wire.Reply] = []
            await worker.execute(call, held.append)
            assert [r.body.status for r in held if isinstance(r.body, wire.Recorded)] == ["sending", "queued"]
        finally:
            await desk.close()
            writer.close()
            await writer.wait_closed()
            await worker.pool.close()
    recovered = Desk(Store(db), [SPEC.routes[0].agent], RemoteReviewers(bridge), desktop)
    try:
        previous = recovered.transfer(ask.id, delivery)
        assert [item.status for item in previous.deliveries] == ["unknown"]
        with pytest.raises(Problem) as retry:
            recovered.transfer(ask.id, Return(id=uid(), target=OTHER))
        assert retry.value.status == 409 and retry.value.failure.code == "already_sent"
        (submitted,) = (local / "received.jsonl").read_text().splitlines()
        assert json.loads(submitted)["params"]["clientUserMessageId"] == delivery.id
    finally:
        await recovered.close()


def test_port_probe_distinguishes_listener_from_closing_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    # This checkout does not own the test listener. Avoid requiring Docker in the unit suite.
    monkeypatch.setattr(manage, "COMPOSE", ("false",))
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen()
        address = server.getsockname()
        port = address[1]
        assert not manage._available(port, "desk", 2028)
        with socket.create_connection(address, timeout=2) as peer:
            connection, _ = server.accept()
            with connection:
                connection.shutdown(socket.SHUT_WR)
                assert peer.recv(1) == b""
            server.close()
            assert manage._available(port, "desk", 2028)
        assert manage._available(port, "desk", 2028)


def test_worker_version_tracks_effective_private_settings(local: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    options = peers()
    original = manage._worker_version("build", options, SPEC)
    monkeypatch.setenv("CODEX_THREAD_ID", uid())
    assert manage._worker_version("build", options, SPEC) == original
    monkeypatch.setenv("CODEX_HOME", str(local / "other"))
    switched = manage._worker_version("build", options, SPEC)
    assert switched != original
    monkeypatch.setenv("FLUME_CODEX_PATH", str(local / "new-cli"))
    changed = manage._worker_version("build", options, SPEC)
    assert changed != switched
    options.acp_agents["claude"].env["EXPLICIT"] = SecretStr("changed-private-value")
    rotated = manage._worker_version("build", options, SPEC)
    assert rotated != changed and len(bytes.fromhex(rotated)) == 32
