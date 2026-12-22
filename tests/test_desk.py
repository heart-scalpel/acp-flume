"""Exercise the real local routes, SQLite journal, ACP process and Codex stdio boundary."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from server.config import Options
from server.desk.app import build_app
from server.desk.conversations import prompt
from server.desk.models import Ask, Delivery, Exchange, Topic
from server.desk.store import Store
from tests.codex_peer import CREATED, ORIGIN, OTHER, UNCERTAIN
from tests.desk_server import local_codex, peers
from tests.test_acp import agent


def uid() -> str:
    return str(uuid4())


@asynccontextmanager
async def serve(root: Path, options: Options | None = None) -> AsyncIterator[httpx.AsyncClient]:
    app = build_app(options or peers(), {"claude": 2}, root / "desk.db", local_codex(root))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:2028/api/",
            headers={"X-Flume-Client": "1"},
        ) as client,
    ):
        yield client


@pytest.fixture(autouse=True)
def isolate_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    async with serve(tmp_path) as http:
        yield http


async def start(client: httpx.AsyncClient, question: str, **kwargs: str) -> Exchange:
    data = {"agent": "claude", "id": uid(), "question": question, **kwargs}
    reply = await client.post("turns", json=data)
    assert reply.status_code == 202, reply.text
    return Exchange.model_validate_json(reply.content)


async def result(client: httpx.AsyncClient, turn: Exchange) -> Exchange:
    reply = await client.get(f"turns/{turn.request.id}?wait=true")
    assert reply.status_code == 200
    return Exchange.model_validate_json(reply.content)


async def test_loopback_boundaries_do_not_echo_prompts_or_expose_commands(client: httpx.AsyncClient) -> None:
    assert (await client.get("ready")).json() == {"service": "acp-flume", "version": 1}
    visible = await client.get("workspace")
    assert visible.status_code == 200 and visible.json()["sessions"] == []
    assert "command" not in visible.text and "env" not in visible.text
    for headers in ({"host": "attacker.invalid"}, {"Origin": "https://unrelated.invalid"}, {"X-Flume-Client": "0"}):
        assert (await client.get("workspace", headers=headers)).status_code == 403
    payload = {"id": uid(), "agent": "claude", "question": "private-body"}
    for extra in (
        {"command": "unsafe"},
        {"agent": "unavailable"},
        {"target": "https://example.com"},
        {"context": "x" * 8001},
        {"question": " "},
        {"source_thread": 42},
        {"target": "inline"},
    ):
        reply = await client.post("turns", json={**payload, **extra})
        assert reply.status_code == 422 and "private-body" not in reply.text
    assert (await client.post("turns", content=b"x" * 128_001)).status_code == 413
    assert (await client.post("turns", content="{}")).status_code == 415
    assert (await client.get(f"sessions/{uid()}")).status_code == 404
    assert (await client.get("sessions/bad")).status_code == 422
    assert (await client.get("workspace")).json()["sessions"] == []


async def test_live_isolation_idempotency_and_inline_receipt(client: httpx.AsyncClient, tmp_path: Path) -> None:
    first, second = await asyncio.gather(
        start(client, "one", context="first-only", source_thread=ORIGIN),
        start(client, "two", context="second-only", source_thread=OTHER),
    )
    assert first.session_id != second.session_id
    one, two = await asyncio.gather(result(client, first), result(client, second))
    assert one.status == two.status == "completed"
    assert one.destination == "inline" and not one.received and not one.deliveries
    assert "first-only" in one.answer and "second-only" not in one.answer
    assert "second-only" in two.answer and "first-only" not in two.answer
    assert "private reasoning" not in one.answer and "another session" not in one.answer
    assert one.answer.split("|")[-1] != two.answer.split("|")[-1]
    assert not (tmp_path / "received.jsonl").exists()
    for _ in range(2):
        ack = await client.post(f"turns/{first.request.id}/receive")
        assert ack.status_code == 200 and ack.json()["received"]
    repeated = await client.post("turns", json=first.request.model_dump())
    assert repeated.status_code == 202 and repeated.json()["session_id"] == first.session_id
    conflict = await client.post("turns", json={**first.request.model_dump(), "question": "changed"})
    assert conflict.status_code == 409
    for extra, code in (({"source_thread": OTHER}, 403), ({"agent": "agy"}, 409)):
        data = {"id": uid(), "session_id": first.session_id, "agent": "claude", "question": "wrong", **extra}
        assert (await client.post("turns", json=data)).status_code == code
    replay = await result(client, await start(client, "recall", session_id=first.session_id, source_thread=ORIGIN))
    assert replay.answer == one.answer
    other = await result(client, await start(client, "next", session_id=second.session_id, target="web"))
    assert other.answer == "next|" + two.answer.split("|")[-1]
    page = await client.get("workspace", params={"thread": ORIGIN})
    assert [s["id"] for s in page.json()["sessions"]] == [first.session_id]
    assert page.json()["sessions"][0]["count"] == 2


async def test_web_follow_up_and_explicit_routes(client: httpx.AsyncClient, tmp_path: Path) -> None:
    threads = await client.get("threads", params={"q": "交互"})
    assert threads.status_code == 200 and "sensitive preview" not in threads.text
    assert threads.json()["items"] == [{"id": OTHER, "title": "交互方案讨论"}]
    initial = await result(
        client, await start(client, "start", context="never include separately", source_thread=ORIGIN)
    )
    web = await result(client, await start(client, "follow up", session_id=initial.session_id))
    assert web.destination == ORIGIN and web.deliveries[0].status == "queued"
    assert web.deliveries[0].thread and web.deliveries[0].thread.id == ORIGIN
    target = {"id": uid(), "target": OTHER}
    url = f"turns/{web.request.id}/deliver"
    for _ in range(2):
        assert (await client.post(url, json=target)).status_code == 202
    forwarded = await result(client, web)
    assert len(forwarded.deliveries) == 2 and forwarded.deliveries[-1].status == "queued"
    assert (await client.post(url, json={**target, "target": "new"})).status_code == 409
    assert (await client.post(url, json={"id": uid(), "target": OTHER})).status_code == 409
    assert (await client.post(url, json={"id": uid(), "target": "new"})).status_code == 202
    final = await result(client, web)
    assert final.deliveries[-1].status == "sent"
    assert final.deliveries[-1].thread and final.deliveries[-1].thread.id == CREATED
    assert (await client.post(url, json={"id": uid(), "target": "new"})).status_code == 409
    rows = [json.loads(line) for line in (tmp_path / "received.jsonl").read_text().splitlines()]
    assert [r["method"] for r in rows] == ["thread/queue/add", "thread/queue/add", "turn/start"]
    assert [r["params"]["threadId"] for r in rows] == [ORIGIN, OTHER, CREATED]
    for row in rows:
        text = row["params"]["input"][0]["text"]
        assert f"http://127.0.0.1:2028/#{web.session_id}" in text
        assert web.answer in text and "never include separately" not in text
    reply = await result(client, await start(client, "last", session_id=initial.session_id, source_thread=CREATED))
    assert reply.destination == "inline" and reply.answer.startswith("last|")
    assert (await client.get(f"sessions/{reply.session_id}")).json()["info"]["count"] == 3


async def test_delivery_failure_keeps_the_answer_without_guessing_a_destination(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    answer = await result(client, await start(client, "original", target=uid()))
    assert answer.status == "completed" and answer.deliveries[0].status == "failed"
    assert not (tmp_path / "received.jsonl").exists()
    url = f"turns/{answer.request.id}/deliver"
    assert (await client.post(url, json={"id": uid(), "target": UNCERTAIN})).status_code == 202
    lost = await result(client, answer)
    assert lost.deliveries[-1].status == "unknown"
    assert (await client.post(url, json={"id": uid(), "target": UNCERTAIN})).status_code == 409
    assert (await client.post(url, json={"id": uid(), "target": OTHER})).status_code == 202
    ok = await result(client, answer)
    assert ok.deliveries[-1].status == "queued" and ok.answer == answer.answer
    assert len((tmp_path / "received.jsonl").read_text().splitlines()) == 2


async def test_busy_cancel_and_discard_partial_text(client: httpx.AsyncClient, tmp_path: Path) -> None:
    task = await start(client, "sleep", target=ORIGIN)
    async with asyncio.timeout(5):
        while True:
            view = await client.get(f"sessions/{task.session_id}")
            if view.json()["turns"][0]["answer"] == "working":
                break
            await asyncio.sleep(0.02)
    preview = Exchange.model_validate_json((await client.get(f"turns/{task.request.id}")).content)
    assert preview.status == "running" and preview.answer == "working"
    busy = await client.post(
        "turns", json={"id": uid(), "agent": "claude", "session_id": task.session_id, "question": "next"}
    )
    assert busy.status_code == 409 and busy.json()["code"] == "busy"
    for _ in range(2):
        cancel = await client.post(f"turns/{task.request.id}/cancel")
        assert cancel.status_code == 200 and cancel.json()["status"] == "cancelled" and cancel.json()["answer"] == ""
    assert (
        await client.post(f"turns/{task.request.id}/deliver", json={"id": uid(), "target": OTHER})
    ).status_code == 409
    assert not (tmp_path / "received.jsonl").exists()
    new = await result(client, await start(client, "after", session_id=task.session_id))
    assert new.status == "completed" and new.answer.startswith("after|")


@pytest.mark.parametrize("issue", ["partial", "rejected", "malformed", "exit", "large", "empty"])
async def test_bad_agent_output_is_never_forwarded(
    client: httpx.AsyncClient, tmp_path: Path, issue: str, caplog: pytest.LogCaptureFixture
) -> None:
    task = await result(client, await start(client, issue, target=ORIGIN))
    assert task.status == "failed" and task.error and not task.answer and not task.deliveries
    assert "sensitive diagnostic" not in task.error + caplog.text
    assert not (tmp_path / "received.jsonl").exists()


async def test_timeout_and_restart_reconstruct_only_successful_turns(tmp_path: Path) -> None:
    async with serve(tmp_path, Options(acp_agents={"claude": agent(timeout=1)})) as client:
        expired = await result(client, await start(client, "sleep"))
        assert expired.status == "failed" and expired.error and "超时" in expired.error
        saved = await result(client, await start(client, "retained", session_id=expired.session_id))
    async with serve(tmp_path) as client:
        cold = await result(client, await start(client, "continue", session_id=saved.session_id))
        assert "retained" in cold.answer and "continue" in cold.answer and "sleep" not in cold.answer
        assert cold.answer.split("|")[-1] != saved.answer.split("|")[-1]
        assert (await client.get(f"sessions/{saved.session_id}")).json()["info"]["count"] == 3


def test_crash_recovery_marks_unconfirmed_results_and_limits_replay(tmp_path: Path) -> None:
    path = tmp_path / "db"
    db = Store(path)
    with pytest.raises(RuntimeError):
        Store(path)
    pending = db.start(Ask(id=uid(), agent="agy", question="x" * 7500, context="y" * 7500))
    sending = db.start(Ask(id=uid(), agent="agy", question="sent"))
    delivery = Delivery(id=uid(), status="sending", target=OTHER)
    db.save(sending.model_copy(update={"answer": "a" * 128000, "status": "completed", "deliveries": [delivery]}))
    db.close()
    recovered = Store(path)
    try:
        assert recovered.get(pending.request.id).status == "failed"
        completed = recovered.get(sending.request.id)
        assert completed.answer and completed.deliveries[0].status == "unknown"
        composed = prompt(pending, [completed] * 8)
        assert len(composed) <= 16000 and composed.endswith(pending.request.question)
        assert pending.request.context in composed
    finally:
        recovered.close()


async def test_parallel_web_replies_stay_in_their_own_codex_queues(client: httpx.AsyncClient, tmp_path: Path) -> None:
    async def conversation(source: str, label: str) -> None:
        initial = await result(client, await start(client, f"#{label}1", source_thread=source))
        assert initial.destination == "inline" and initial.answer.startswith(f"#{label}1|")
        received = await client.post(f"turns/{initial.request.id}/receive")
        assert received.status_code == 200
        for step in (2, 3):
            follow = await start(client, f"#{label}{step}", session_id=initial.session_id)
            repeated = await client.post("turns", json=follow.request.model_dump())
            assert repeated.status_code == 202
            done = await result(client, follow)
            assert done.destination == source and done.status == "completed"
            assert [d.status for d in done.deliveries] == ["queued"]
            assert done.answer.split("|")[-1] == initial.answer.split("|")[-1]

    await asyncio.gather(conversation(ORIGIN, "A"), conversation(OTHER, "B"))
    messages = [json.loads(line)["params"] for line in (tmp_path / "received.jsonl").read_text().splitlines()]
    assert len(messages) == len({m["clientUserMessageId"] for m in messages}) == 4
    for thread, label in ((ORIGIN, "A"), (OTHER, "B")):
        texts = [m["input"][0]["text"] for m in messages if m["threadId"] == thread]
        assert len(texts) == 2
        for step, text in enumerate(texts, 2):
            assert f"#{label}{step}" in text
            assert ("#B" if label == "A" else "#A") not in text


async def discussion(client: httpx.AsyncClient, question: str = "live discussion", **fields: str | bool) -> Topic:
    data = {"id": uid(), "members": ["claude", "agy"], "question": question, **fields}
    response = await client.post("topics", json=data)
    assert response.status_code == 202, response.text
    return Topic.model_validate_json(response.content)


async def wait_topic(client: httpx.AsyncClient, topic: Topic, condition: Callable[[Topic], bool]) -> Topic:
    async with asyncio.timeout(25):
        while True:
            reply = await client.get(f"topics/{topic.info.id}")
            assert reply.status_code == 200, reply.text
            current = Topic.model_validate_json(reply.content)
            if condition(current):
                return current
            await asyncio.sleep(0.05)


def methods(root: Path) -> list[str]:
    return [json.loads(x)["method"] for x in (root / "topic-log.jsonl").read_text().splitlines()]


async def test_batch_archive_is_atomic_persistent_and_preserves_history(tmp_path: Path) -> None:
    async with serve(tmp_path) as web:
        first = await result(web, await start(web, "retain this", source_thread=ORIGIN))
        key = first.session_id
        # The two namespaces can have the same ID.
        topic = await discussion(web, "also retain this", source_thread=ORIGIN, id=key)
        topic = await wait_topic(web, topic, lambda t: t.info.state == "completed")
        before = (await web.get("workspace")).json()
        single = {"kind": "session", "id": key}
        group = {"kind": "topic", "id": key}
        batch = {"archived": True, "items": [single, group]}
        invalid_payloads: list[dict[str, object]] = [
            {"archived": "false"},
            {"items": []},
            {"items": [{"kind": "other", "id": key}]},
            {"items": [{"kind": "topic", "id": "bad"}]},
            {"permanent": True},
        ]
        for invalid in invalid_payloads:
            assert (await web.post("archive", json={**batch, **invalid})).status_code == 422
        missing = {"items": [single, {"kind": "topic", "id": uid()}]}
        assert (await web.post("archive", json={**batch, **missing})).status_code == 404
        assert (await web.get("workspace")).json() == before
        assert (await web.post("archive", json={**batch, "items": [single]})).status_code == 200
        remaining = (await web.get("workspace")).json()
        assert not remaining["sessions"] and remaining["topics"] == before["topics"]
        for _ in range(2):
            response = await web.post("archive", json=batch)
            assert response.status_code == 200
            assert not response.json()["sessions"] and not response.json()["topics"]
        assert (await web.get("archive")).json() == before

    async with serve(tmp_path) as web:
        assert (await web.get("archive")).json() == before
        assert (await web.get("workspace", params={"thread": ORIGIN})).json() == before
        other = (await web.get("workspace", params={"thread": OTHER})).json()
        assert not other["sessions"] and not other["topics"]
        assert (await web.get(f"sessions/{key}")).json()["turns"] == [first.model_dump(mode="json")]
        saved = Topic.model_validate_json((await web.get(f"topics/{key}")).content)
        assert saved.rounds == topic.rounds and saved.dialogue == topic.dialogue
        assert methods(tmp_path).count("thread/queue/add") == 1
        for _ in range(2):
            restored = await web.post("archive", json={**batch, "archived": False})
            assert restored.status_code == 200 and restored.json() == before
        hidden = (await web.get("archive")).json()
        assert not hidden["sessions"] and not hidden["topics"]


async def test_archiving_keeps_active_work_and_codex_followups(client: httpx.AsyncClient) -> None:
    turn = await start(client, "live discussion", source_thread=ORIGIN)
    request = {"archived": True, "items": [{"kind": "session", "id": turn.session_id}]}
    assert (await client.post("archive", json=request)).status_code == 200
    assert (await result(client, turn)).status == "completed"
    followup = await start(client, "next", session_id=turn.session_id, source_thread=ORIGIN)
    assert (await result(client, followup)).status == "completed"
    assert not (await client.get("workspace")).json()["sessions"]
    assert (await client.get("archive")).json()["sessions"][0]["count"] == 2


async def test_cancelling_a_closing_writer_still_reaps_its_process(tmp_path: Path) -> None:
    (tmp_path / "delay-exit").touch()
    stdin: asyncio.Future[asyncio.StreamWriter] = asyncio.get_running_loop().create_future()

    async def connect() -> None:
        async with local_codex(tmp_path).connect() as rpc:
            assert not await rpc.queued(ORIGIN)
            stdin.set_result(rpc.writer)

    async with asyncio.timeout(5):
        writer = asyncio.create_task(connect())
        stream = await stdin
        await stream.wait_closed()
        writer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await writer
        assert (tmp_path / "closed").exists()


async def test_discussion_interjections_and_exactly_one_synthesis(client: httpx.AsyncClient, tmp_path: Path) -> None:
    topic = await discussion(client, source_thread=ORIGIN)
    repeated = await discussion(client, source_thread=ORIGIN, id=topic.info.id)
    assert topic.info.id == repeated.info.id
    topic = await wait_topic(client, topic, lambda t: t.rounds[0].brief == "injected")
    assert topic.info.thread and topic.info.thread.id == CREATED
    assert methods(tmp_path) == ["thread/start", "thread/inject_items"]
    for thread in (ORIGIN, CREATED, OTHER):
        workspace = (await client.get("workspace", params={"thread": thread})).json()
        assert workspace["sessions"] == [] and len(workspace["topics"]) == int(thread != OTHER)
    path = f"topics/{topic.info.id}/posts"
    note = {"id": uid(), "to": "codex", "question": "说说成本", "epoch": 1}
    assert (await client.post(path, json={**note, "source_thread": OTHER})).status_code == 403
    assert (await client.post(path, json={**note, "to": "other"})).status_code == 422
    assert (await client.post(path, json={**note, "epoch": 2})).status_code == 409
    assert (await client.post(path, json=note)).status_code == 202
    directed = {"id": uid(), "to": "agy", "question": "只问你", "context": "摘选", "source_thread": CREATED, "epoch": 1}
    for _ in range(2):
        assert (await client.post(path, json=directed)).status_code == 202
    assert (await client.post(path, json={**note, "question": "冲突"})).status_code == 409
    done = await wait_topic(client, topic, lambda t: t.info.state == "completed")
    assert "private progress" not in done.model_dump_json()
    assert len(done.dialogue) == 2 and done.dialogue[-1].answer.startswith("本轮综合完成")
    assert all(t.completed_at and t.created_at <= t.completed_at for t in done.dialogue)
    assert done.dialogue[0].client_id == note["id"]
    assert all(r.sync == "injected" for p in done.rounds[0].posts for r in p.replies)
    assert len(done.rounds[0].posts) == 3
    assert done.rounds[0].posts[-1].replies[0].agent == "agy"
    # The extra silent item is the directed public question with its attachment.
    assert methods(tmp_path).count("thread/start") == 1 and methods(tmp_path).count("thread/inject_items") == 5
    references = [
        json.loads(line)["params"]["items"][0]["content"][0]["text"]
        for line in (tmp_path / "topic-log.jsonl").read_text().splitlines()
        if json.loads(line)["method"] == "thread/inject_items"
    ]
    assert any("摘选" in ref and "只问你" in ref for ref in references)
    queued = [json.loads(m)["params"] for m in (tmp_path / "received.jsonl").read_text().splitlines()]
    assert len(queued) == 2 and all(q["threadId"] == CREATED for q in queued)
    assert "查看实时讨论" in queued[-1]["input"][0]["text"]
    assert "摘选" not in json.dumps(queued, ensure_ascii=False)
    follow = {"id": uid(), "to": "claude", "question": "later", "epoch": 1}
    assert (await client.post(path, json=follow)).status_code == 202
    await wait_topic(client, topic, lambda t: t.rounds[0].posts[-1].replies[0].sync == "injected")
    assert methods(tmp_path).count("thread/queue/add") == 2


async def test_revision_keeps_binding_and_discards_late_results(client: httpx.AsyncClient, tmp_path: Path) -> None:
    topic = await discussion(client, "sleep")
    await wait_topic(
        client, topic, lambda t: t.rounds[0].posts[0].replies[0].text == "working" and t.info.thread is not None
    )
    path = f"topics/{topic.info.id}/posts"
    revision = {"id": uid(), "question": "new scope", "to": "all", "epoch": 1}
    for _ in range(2):
        assert (await client.post(path, json=revision)).status_code == 202
    done = await wait_topic(client, topic, lambda t: t.info.state == "completed")
    assert len(done.rounds) == 2 and done.rounds[0].summary.status == "superseded"
    assert all(r.status == "cancelled" and not r.text for r in done.rounds[0].posts[0].replies)
    assert done.rounds[1].posts[0].request.epoch == 2
    assert "working" not in done.model_dump_json()
    assert methods(tmp_path).count("thread/start") == methods(tmp_path).count("thread/queue/add") == 1


async def test_topic_rejects_invalid_members_and_reports_total_failure(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    for members in (["claude"], ["agy", "agy"], ["unknown", "claude"], ["codex", "agy"]):
        assert (
            await client.post("topics", json={"id": uid(), "members": members, "question": "test"})
        ).status_code == 422
    topic = await discussion(client, "partial")
    done = await wait_topic(client, topic, lambda t: t.info.state == "empty")
    assert all(r.status == "failed" and not r.text for r in done.rounds[0].posts[0].replies)
    followup = {"id": uid(), "epoch": 1, "to": "reviewers", "question": "再讨论"}
    response = await client.post(f"topics/{topic.info.id}/posts", json=followup)
    assert response.status_code == 409 and response.json()["code"] == "no_reviewers"
    assert "thread/queue/add" not in methods(tmp_path)


async def test_unconfirmed_creation_never_repeats(tmp_path: Path) -> None:
    (tmp_path / "drop-create").touch()
    async with serve(tmp_path) as client:
        topic = await discussion(client, "short")
        await wait_topic(client, topic, lambda t: t.info.binding == "unknown")
    async with serve(tmp_path) as client:
        same = await discussion(client, "short", id=topic.info.id)
        assert same.info.binding == "unknown"
        assert (await client.post(f"topics/{topic.info.id}/retry")).status_code == 409
    assert methods(tmp_path) == ["thread/start"]


async def test_sync_retry_and_lost_queue_ack(tmp_path: Path) -> None:
    block = tmp_path / "reject-inject"
    block.touch()
    async with serve(tmp_path) as client:
        topic = await discussion(client, "first")
        fail = await wait_topic(client, topic, lambda t: t.rounds[0].brief == "failed")
        assert fail.info.error and "thread/queue/add" not in methods(tmp_path)
        block.unlink()
        (tmp_path / "drop-queue").touch()
        assert (await client.post(f"topics/{topic.info.id}/retry")).status_code == 202
        done = await wait_topic(client, topic, lambda t: t.info.state == "completed")
        assert len(done.dialogue) == 1
    async with serve(tmp_path) as client:
        again = await discussion(client, "first", id=topic.info.id)
        assert again.info.state == "completed"
    assert methods(tmp_path).count("thread/queue/add") == 1


async def test_discussion_missing_reviewer_does_not_block_the_other(tmp_path: Path) -> None:
    options = Options(acp_agents={"claude": agent(), "agy": agent(mode="plan")})
    async with serve(tmp_path, options) as client:
        topic = await discussion(client, "decision")
        done = await wait_topic(client, topic, lambda t: t.info.state == "completed")
        one, two = done.rounds[0].posts[0].replies
        assert one.sync == "injected" and two.sync == "skipped" and two.status == "failed"
        assert len(done.dialogue) == 1 and "agy（缺席）" in done.dialogue[0].question
        assert methods(tmp_path).count("thread/inject_items") == 2
        assert methods(tmp_path).count("thread/queue/add") == 1


async def test_group_followups_skip_failed_reviewers_even_when_already_waiting(tmp_path: Path) -> None:
    options = Options(acp_agents={"claude": agent(), "agy": agent(mode="plan")})
    async with serve(tmp_path, options) as client:
        topic = await discussion(client, "decision")
        path = f"topics/{topic.info.id}/posts"
        note = {"id": uid(), "epoch": 1, "to": "reviewers", "question": "排队互评"}
        queued = Topic.model_validate_json((await client.post(path, json=note)).content)
        assert [r.status for r in queued.rounds[0].posts[-1].replies] == ["waiting", "waiting"]
        done = await wait_topic(client, topic, lambda t: t.info.state == "completed")
        assert [(r.agent, r.status) for r in done.rounds[0].posts[-1].replies] == [("claude", "completed")]
    async with serve(tmp_path, peers()) as client:
        assert (await client.post(path, json=note)).status_code == 202
        assert (await client.post(path, json={**note, "question": "冲突"})).status_code == 409
        assert (await client.post(path, json={**note, "id": uid(), "question": "再评"})).status_code == 202
        final = await wait_topic(client, topic, lambda t: t.rounds[0].posts[-1].replies[0].sync == "injected")
        assert len(final.rounds[0].posts) == 3
        assert [r.agent for r in final.rounds[0].posts[-1].replies] == ["claude"]
        assert final.rounds[0].summary == done.rounds[0].summary
        assert methods(tmp_path).count("thread/queue/add") == 1


async def test_concurrent_retries_and_distinct_topics_are_isolated(client: httpx.AsyncClient, tmp_path: Path) -> None:
    token = uid()
    copies = await asyncio.gather(*(discussion(client, "topic-alpha", id=token) for _ in range(6)))
    first = await wait_topic(client, copies[0], lambda t: t.info.state == "completed")
    second = await wait_topic(client, await discussion(client, "topic-bravo"), lambda t: t.info.state == "completed")
    assert first.info.thread and second.info.thread and first.info.thread.id != second.info.thread.id
    assert "topic-alpha" not in second.model_dump_json() and "topic-bravo" not in first.model_dump_json()
    assert len(first.dialogue) == len(second.dialogue) == 1
    assert methods(tmp_path).count("thread/start") == methods(tmp_path).count("thread/queue/add") == 2


async def test_crash_after_inject_keeps_the_reference_without_replaying_it(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        original = await discussion(client, "review")
        done = await wait_topic(client, original, lambda t: t.info.state == "completed")
    # Recreate the last durable state before the second silent write returned.
    second = done.rounds[0].posts[0].replies[1]
    second.sync = "injecting"
    done.rounds[0].summary.status = "collecting"
    done.rounds[0].summary.id = uid()
    done.rounds[0].summary.turn_id = None
    done.rounds[0].summary.receipt = None
    store = Store(tmp_path / "desk.db")
    try:
        store.save_topic(done)
    finally:
        store.close()
    before = methods(tmp_path)
    async with serve(tmp_path) as client:
        recovered = await discussion(client, "review", id=original.info.id)
        assert recovered.info.error and recovered.rounds[0].posts[0].replies[1].sync == "unknown"
        assert (await client.post(f"topics/{original.info.id}/retry")).status_code == 409
        assert recovered.rounds[0].posts[0].replies[1].text == second.text
    assert methods(tmp_path) == before
