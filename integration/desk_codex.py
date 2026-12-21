"""Opt-in round trip through the installed Codex CLI, with an isolated home and local model."""

import asyncio
import json
import sys
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event
from threading import Thread as Worker
from typing import Literal
from uuid import uuid4

import httpx
import pytest

from acp_flume import activity
from server.desk import projects
from server.desk.codex import Codex
from server.desk.models import (
    Ask,
    Delivery,
    Dispatch,
    Exchange,
    Note,
    Post,
    ProjectTask,
    Reply,
    Round,
    Thread,
    Topic,
    TopicInfo,
    uid,
)
from server.desk.store import Store, now


@pytest.fixture
def allow_reply() -> Event:
    signal = Event()
    signal.set()
    return signal


@pytest.fixture
def local_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_reply: Event) -> Iterator[list[bytes]]:
    requests: list[bytes] = []

    class LocalModel(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            requests.append(self.rfile.read(int(self.headers["Content-Length"])))
            held = not allow_reply.is_set()
            if not allow_reply.wait(20):
                self.send_error(504)
                return
            item = {
                "id": "msg_1",
                "type": "message",
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Flume OK", "annotations": []}],
            }
            response = {"id": "resp_1", "object": "response", "status": "in_progress", "output": []}
            events: dict[str, dict[str, object]] = {
                "response.created": {"response": response},
                "response.output_item.done": {"output_index": 0, "item": item},
                "response.completed": {"response": {**response, "status": "completed", "output": [item]}},
            }
            stream = "".join(
                f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n" for kind, data in events.items()
            ).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(stream)))
                self.end_headers()
                self.wfile.write(stream)
            except (BrokenPipeError, ConnectionResetError):
                if not held:
                    raise
                self.log_message("Client interrupted the held request")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    with ThreadingHTTPServer(("127.0.0.1", 0), LocalModel) as server:
        (tmp_path / "config.toml").write_text(f"""model_provider = "localqa"
model = "gpt-5.4"
[model_providers.localqa]
name = "Local QA"
base_url = "http://127.0.0.1:{server.server_port}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
requires_openai_auth = false
""")
        worker = Worker(target=server.serve_forever)
        worker.start()
        try:
            yield requests
        finally:
            allow_reply.set()
            server.shutdown()
            worker.join()


async def test_codex_creates_thread_and_persists_queued_answer(local_model: list[bytes], allow_reply: Event) -> None:
    codex = Codex(port=21728)
    turn = Exchange(
        session_id=str(uuid4()),
        request=Ask(id=str(uuid4()), agent="claude", question="flume-question", context="private-note"),
        destination="new",
        created_at=now(),
        status="completed",
        answer="flume-answer",
    )
    receipts: list[tuple[str, str]] = []
    sent = asyncio.Event()

    def record(thread: Thread, status: str) -> None:
        receipts.append((thread.id, status))
        if status == "sent":
            sent.set()

    async with asyncio.timeout(60):
        allow_reply.clear()
        async with asyncio.TaskGroup() as group:
            group.create_task(codex.deliver(turn, Delivery(id=str(uuid4()), target="new", status="sending"), record))
            try:
                await asyncio.wait_for(sent.wait(), timeout=15)
                assert activity._sleep.users == int(sys.platform == "darwin")
            finally:
                allow_reply.set()
        assert not activity._sleep.users
        thread_id = receipts[0][0]
        assert receipts == [(thread_id, "sending"), (thread_id, "sent")]
        async with codex.connect() as rpc:
            read = await rpc.call("thread/read", threadId=thread_id, includeTurns=True)
            assert isinstance(read, dict)
            (first,) = read["thread"]["turns"]
            assert first["status"] == "completed"
            assert [item["type"] for item in first["items"]] == ["userMessage", "agentMessage"]
            assert "Flume OK" in str(first)
        threads = await codex.list_threads("", None)
        assert [t.id for t in threads.items] == [thread_id]
        delivery = Delivery(id=str(uuid4()), target=thread_id, status="sending")
        await codex.deliver(turn, delivery, record)
        assert receipts[-1] == (thread_id, "queued")
        async with codex.connect() as rpc:
            queue = await rpc.call("thread/queue/list", threadId=thread_id)
            assert isinstance(queue, dict)
            (pending,) = queue["data"]
            assert pending["clientUserMessageId"] == delivery.id
    (request,) = local_model
    for message in (request, json.dumps(pending).encode()):
        assert b"flume-question" in message and b"flume-answer" in message
        assert f"http://127.0.0.1:21728/#{turn.session_id}".encode() in message
        assert b"private-note" not in message


async def test_native_project_binding_survives_reconnect(
    local_model: list[bytes], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(projects, "_DIRECTORY", tmp_path / "control")
    directory = tmp_path / "project with spaces"
    await asyncio.to_thread(directory.mkdir)
    codex = Codex()
    source = uid()

    async def launch(new_thread: bool) -> ProjectTask:
        request = projects.Register(
            request=uid(), thread=source, directory=str(directory), agents=["codex"], new_thread=new_thread
        )
        reply = await asyncio.to_thread(projects.control, codex.port, request)
        assert reply.project
        return ProjectTask(id=request.request, thread=source, project=reply.project)

    async with asyncio.timeout(60), codex.projects.listen():
        async with codex.connect() as rpc:
            thread = await rpc.create("Project QA", source, task=await launch(True))
            await rpc.rename(thread)
            await rpc.inject(thread.id, "reference")
        async with codex.connect() as rpc:
            assert await rpc.resume(thread.id)
            assert not local_model
            post = await launch(False)
            await rpc.enqueue(thread.id, post.id, "project-question", task=post)
            while True:
                turns = await rpc.history(thread.id)
                if turns and turns[-1].status != "running":
                    break
                await asyncio.sleep(0.1)
            assert turns[-1].status == "completed" and turns[-1].client_id == post.id
            assert len(local_model) == 1


async def test_silent_context_survives_reconnect_and_queue_consumes_once(local_model: list[bytes]) -> None:
    codex = Codex()
    async with asyncio.timeout(60):
        async with codex.connect() as rpc:
            thread = await rpc.create("Flume QA", None)
            await rpc.call("thread/name/set", threadId=thread.id, name=thread.title)
            await rpc.inject(thread.id, "first-reference")
            assert not await rpc.history(thread.id)
            assert not local_model
        async with codex.connect() as rpc:
            await rpc.call("thread/resume", threadId=thread.id, excludeTurns=True)
            await rpc.inject(thread.id, "second-reference")
            assert not await rpc.history(thread.id)
            assert not local_model
            key = str(uuid4())
            await rpc.enqueue(thread.id, key, "synthesize-once")
            while True:
                turns = await rpc.history(thread.id)
                if turns and turns[-1].status != "running":
                    break
                await asyncio.sleep(0.1)
            assert not await rpc.queued(thread.id)
        async with codex.connect() as rpc:
            (saved,) = await rpc.history(thread.id)
            assert saved.client_id == key and saved.status == "completed"
            assert saved.answer == "Flume OK" and saved.question == "synthesize-once"
            assert not await rpc.history(thread.id, after=saved.id)
        (call,) = local_model
        for token in [b"first-reference", b"second-reference", b"synthesize-once"]:
            assert call.count(token) == 1


async def test_discussion_two_way_native_history_while_reviewers_run(local_model: list[bytes], tmp_path: Path) -> None:
    from server.desk.app import build_app
    from tests.desk_server import peers
    from tests.test_desk import discussion, wait_topic

    codex = Codex()
    app = build_app(peers(), {}, tmp_path / "topics.sqlite3", codex)
    async with (
        asyncio.timeout(65),
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:2028/api/",
            headers={"X-Flume-Client": "1"},
        ) as client,
    ):
        topic = await discussion(client, "sleep")
        path = f"topics/{topic.info.id}/posts"
        started = await wait_topic(client, topic, lambda t: t.rounds[0].brief == "injected")
        assert started.info.thread and not local_model
        tid = started.info.thread.id
        # A different Codex process writes a normal user turn while the topic is collecting.
        async with codex.connect() as desktop:
            await desktop.call("thread/resume", threadId=tid, excludeTurns=True)
            answer = await desktop.call(
                "turn/start",
                threadId=tid,
                clientUserMessageId=uid(),
                input=[{"type": "text", "text": "native-interjection"}],
            )
            assert isinstance(answer, dict)
            await desktop.finish(tid, answer["turn"]["id"])
            mirrored = await wait_topic(
                client, topic, lambda t: len(t.dialogue) == 1 and t.dialogue[0].status == "completed"
            )
            assert mirrored.dialogue[0].question == "native-interjection" and mirrored.dialogue[0].answer == "Flume OK"
            assert len(local_model) == 1 and mirrored.info.state == "collecting"
            public = {"to": "none", "id": uid(), "question": "公开说明 🐈", "epoch": 1}
            assert (await client.post(path, json=public)).status_code == 202
            web = {"to": "codex", "id": uid(), "question": "web-interjection", "epoch": 1}
            for _ in range(2):
                assert (await client.post(path, json=web)).status_code == 202
            queued = await wait_topic(
                client, topic, lambda t: bool(t.rounds[0].posts[-1].dispatch and t.rounds[0].posts[-1].dispatch.receipt)
            )
            assert not queued.info.error
            # Leave the active writer in charge of draining the Web entry.
            await wait_topic(client, topic, lambda t: len(t.dialogue) == 2 and t.dialogue[-1].status == "completed")
            assert len(local_model) == 2 and b"web-interjection" in local_model[-1]
            assert local_model[-1].count("公开说明 🐈".encode()) == 1
            revision = {"to": "all", "id": uid(), "question": "final-brief", "epoch": 1}
            assert (await client.post(path, json=revision)).status_code == 202
            # The writer stays open until the summary AND its inputs are confirmed.
            done = await wait_topic(client, topic, lambda t: t.info.state == "completed")
            assert done.info.thread == started.info.thread and not done.waiting
            assert done.rounds[0].posts[1].notice == "attached"
            assert len(local_model) == 3 and len(done.dialogue) == 3
            rnd = done.rounds[-1]
            assert rnd.summary.turn_id == done.dialogue[-1].id
            assert done.dialogue[-1].answer == "Flume OK" and rnd.brief == "attached"
            assert rnd.summary.bundle and rnd.summary.bundle.questions == [revision["id"]]
            assert all(reply.sync == "attached" for reply in rnd.posts[0].replies)
            body = json.loads(local_model[-1])["input"][-1]["content"][0]["text"]
            assert body == done.dialogue[-1].question
            items = [json.loads(line) for line in body.splitlines() if line.startswith("{")]
            assert items[0]["原文"] == "final-brief" and len(items) == 3
            for reply in rnd.posts[0].replies:
                assert sum(i["来源"] == reply.agent and i["原文"] == reply.text for i in items) == 1
            async with codex.connect() as check:
                assert not await check.resume(tid)
                assert not await check.queued(tid)
                assert len(await check.history(tid)) == 3


async def test_open_desktop_recovers_one_bundle_with_four_replies(local_model: list[bytes], tmp_path: Path) -> None:
    """A restart must finish a blocked discussion, even with no Web tab open."""
    from server.desk.service import Desk
    from tests.desk_server import peers

    codex = Codex()
    database = tmp_path / "blocked.sqlite3"
    members = ["claude", "agy"]
    async with asyncio.timeout(45), codex.connect() as desktop:
        thread = await desktop.create("Open desktop", None)
        await desktop.rename(thread)
        posts = [
            Post(
                request=Note(id=uid(), epoch=1, question=question, to="reviewers" if i else "all"),
                notice="pending" if i else "skipped",
                created_at=10 * i + 1,
                replies=[
                    Reply(
                        agent=name,
                        status="completed",
                        text=f"{name} 的第 {i} 条回复\n" + ('含 "引号" 和表情 🌤️' if i else "原文" * 8_100),
                        updated_at=10 * i + 2,
                    )
                    for name in members
                ],
            )
            for i, question in enumerate(["高亮阅读", "卡住了吗？"])
        ]
        info = TopicInfo(
            id=uid(), members=members, origin=None, title=thread.title, thread=thread, binding="ready", updated_at=now()
        )
        original = Topic(info=info, rounds=[Round(posts=posts)])
        store = Store(database)
        try:
            store.save_topic(original)
        finally:
            store.close()
        desk = Desk.local(peers(), {}, Store(database), codex)
        try:
            room = desk.discussions.room(info.id)
            while room.topic.info.state != "queued":
                assert not room.topic.info.error
                await asyncio.sleep(0.05)
            pending = room.topic.rounds[0]
            assert pending.summary.receipt and pending.summary.bundle and pending.brief == "pending"
            assert len(pending.summary.bundle.replies) == 4
            assert all(r.sync == "pending" for p in pending.posts for r in p.replies)
            # Lose Flume after queue/add, then add a publication that was NOT in its snapshot.
            late = Note(id=uid(), epoch=1, question="迟到的公开说明", to="none")
            room.post(late)
        finally:
            await desk.close()
        desk = Desk.local(peers(), {}, Store(database), codex)
        try:
            room = desk.discussions.room(info.id)
            while room.topic.info.state != "completed" or not room.topic.waiting:
                assert not room.topic.info.error
                await asyncio.sleep(0.1)
            saved = room.topic.rounds[0]
            assert saved.summary.receipt == pending.summary.receipt
            assert saved.summary.id == original.rounds[0].summary.id
            assert saved.brief == saved.posts[1].notice == "attached" and saved.posts[-1].notice == "pending"
            assert all(r.sync == "attached" for p in saved.posts for r in p.replies)
            (turn,) = room.topic.dialogue
            (request,) = local_model
            body = json.loads(request)["input"][-1]["content"][0]["text"]
            assert body == turn.question and late.question not in body
            records = [json.loads(line) for line in body.splitlines() if line.startswith("{")]
            assert len(records) == 6
            for post in posts:
                assert sum(row["原文"] == post.request.question for row in records) == 1
                for reply in post.replies:
                    assert sum(row["原文"] == reply.text and row["来源"] == reply.agent for row in records) == 1
            assert not await desktop.queued(thread.id)
            assert len(await desktop.history(thread.id)) == 1
        finally:
            await desk.close()


async def test_revision_interrupts_only_the_superseded_synthesis(
    local_model: list[bytes], allow_reply: Event, tmp_path: Path
) -> None:
    from server.desk.app import build_app
    from tests.desk_server import peers
    from tests.test_desk import discussion, wait_topic

    app = build_app(peers(), {}, tmp_path / "revision.sqlite3", Codex())
    async with (
        asyncio.timeout(55),
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:2028/api/",
            headers={"X-Flume-Client": "1"},
        ) as client,
    ):
        allow_reply.clear()
        initial = await discussion(client, "first-version")
        running = await wait_topic(client, initial, lambda t: bool(local_model) and t.info.state == "running")
        assert activity._sleep.users == int(sys.platform == "darwin")
        revision = {"to": "all", "id": uid(), "question": "new-version", "epoch": 1}
        assert (await client.post(f"topics/{initial.info.id}/posts", json=revision)).status_code == 202
        stopped = await wait_topic(
            client, initial, lambda t: t.dialogue[0].status == "interrupted" or bool(t.info.error)
        )
        assert not stopped.info.error and stopped.rounds[0].summary.status == "superseded"
        allow_reply.set()
        done = await wait_topic(client, initial, lambda t: t.info.state == "completed")
        assert len(local_model) == 2 and b"new-version" in local_model[-1]
        assert running.info.thread == done.info.thread
        assert [turn.status for turn in done.dialogue] == ["interrupted", "completed"]
        assert done.dialogue[-1].client_id == done.rounds[1].summary.id
        assert not activity._sleep.users


async def test_restart_recovers_pending_receipt_before_any_web_view(local_model: list[bytes], tmp_path: Path) -> None:
    from server.desk.service import Desk
    from tests.desk_server import peers

    codex = Codex()
    members = ["claude", "agy"]
    async with codex.connect() as creator:
        thread = await creator.create("recovery", None)
        await creator.inject(thread.id, "recover-brief")
        for name in members:
            await creator.inject(thread.id, f"recover-{name}")
    # The journal has the intent. The receiver has the queue item. The sender
    # died before committing the receipt or submitting another RPC.
    note = Note(id=uid(), question="recover-brief", to="all", epoch=1)
    replies = [
        Reply(agent=name, status="completed", sync="injected", text=f"recover-{name}", updated_at=now())
        for name in members
    ]
    post = Post(request=note, replies=replies, created_at=now())
    rnd = Round(posts=[post], brief="injected", summary=Dispatch(status="sending"))
    info = TopicInfo(
        id=uid(), members=members, origin=None, title=thread.title, thread=thread, binding="ready", updated_at=now()
    )
    database = tmp_path / "recovery.sqlite3"
    store = Store(database)
    try:
        store.save_topic(Topic(info=info, rounds=[rnd]))
    finally:
        store.close()
    async with codex.connect() as sender:
        receipt = await sender.enqueue(thread.id, rnd.summary.id, "recover-once")
        assert await sender.queued(thread.id) == {rnd.summary.id: receipt}
        assert not local_model
    desk = Desk.local(peers(), {}, Store(database), codex)
    try:
        topic = desk.discussions.room(info.id).topic
        async with asyncio.timeout(30):
            while topic.info.state != "completed":
                assert not topic.info.error
                await asyncio.sleep(0.1)
        assert topic.rounds[0].summary.receipt == receipt
        assert len(topic.dialogue) == 1 and topic.dialogue[0].client_id == rnd.summary.id
        (request,) = local_model
        assert request.count(b"recover-once") == 1
        async with codex.connect() as reader:
            assert not await reader.queued(thread.id)
    finally:
        await desk.close()


@pytest.mark.parametrize(
    ("binding", "stage"),
    [
        ("creating", "unnamed"),
        ("creating", "named"),
        ("ready", "unnamed"),
        ("ready", "named"),
        ("ready", "switched"),
    ],
)
async def test_restart_before_first_brief(
    local_model: list[bytes],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    binding: Literal["creating", "ready"],
    stage: Literal["unnamed", "named", "switched"],
) -> None:
    from server.desk.service import Desk
    from tests.desk_server import peers

    named = stage != "unnamed"
    codex = Codex()
    async with codex.connect() as creator:
        thread = await creator.create("binding recovery", None)
        if named:
            await creator.rename(thread.model_copy(update={"title": "My custom title"}))
    # Older releases recorded "ready" before name/set made the empty thread durable.
    note = Note(id=uid(), question="first-brief", to="all", epoch=1)
    members = ["claude", "agy"]
    info = TopicInfo(
        id=note.id, members=members, origin=None, title=thread.title, thread=thread, binding=binding, updated_at=now()
    )
    replies = [Reply(agent=name, status="completed", text=f"answer-{name}", updated_at=now()) for name in members]
    post = Post(request=note, replies=replies, created_at=now())
    database = tmp_path / "binding.sqlite3"
    store = Store(database)
    try:
        store.save_topic(Topic(info=info, rounds=[Round(posts=[post])]))
    finally:
        store.close()
    if stage == "switched":
        other = tmp_path / "other"
        other.mkdir()
        (other / "config.toml").write_bytes((tmp_path / "config.toml").read_bytes())
        monkeypatch.setenv("CODEX_HOME", str(other))
    desk = Desk.local(peers(), {}, Store(database), codex)
    try:
        room = desk.discussions.room(note.id)
        async with asyncio.timeout(30):
            assert room.worker
            await room.worker
            if stage != "named":
                assert room.topic.info.binding == "failed" and not local_model
                assert room.topic.info.thread == thread
                monkeypatch.setenv("CODEX_HOME", str(tmp_path))
                room.retry()
                assert room.worker
                await room.worker
        result = room.topic
        assert not result.info.error and result.info.state == "completed"
        assert result.info.binding == "ready" and result.info.thread
        assert (result.info.thread.id == thread.id) == named
        assert len(result.dialogue) == 1 and result.dialogue[0].client_id == result.rounds[0].summary.id
        if named:
            async with codex.connect() as reader:
                saved = await reader.call("thread/read", threadId=thread.id, includeTurns=False)
                assert isinstance(saved, dict) and saved["thread"]["name"] == "My custom title"
        (prompt,) = local_model
        for text in (b"answer-claude", b"answer-agy"):
            assert prompt.count(text) == 1
    finally:
        await desk.close()
