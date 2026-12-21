"""Exercise host-local launches with real Unix sockets, SQLite, stdio agents and file side effects."""

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from acp_flume.acp import IsolatedSession
from server.config import Options
from server.desk import projects
from server.desk.app import build_app
from server.desk.models import DEFAULT_PORT, Ask, Problem, ProjectTask, uid
from server.desk.projects import Decide, Inspect, Permission, Register, Toolchain, control
from server.desk.store import Store
from tests.codex_peer import CREATED, ORIGIN, OTHER
from tests.desk_server import local_codex
from tests.test_acp import agent
from tests.test_desk import discussion, result, start, wait_topic


@pytest.fixture
def directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(projects, "_DIRECTORY", tmp_path / "control")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("FLUME_TEST_PRIVATE", "must not pass")
    project = tmp_path / "native-project"
    for label in ["service", "project tools"]:
        folder = project / label
        folder.mkdir(parents=True)
        tool = folder / "fixture-tool"
        tool.write_text(f"#!/bin/sh\necho '{label}'\n")
        tool.chmod(0o700)
    monkeypatch.setenv("PATH", f"{project / 'service'}:{os.environ['PATH']}")
    return project


@pytest.fixture
async def client(directory: Path) -> AsyncIterator[httpx.AsyncClient]:
    root = directory.parent
    spec = agent().model_copy(update={"isolated": IsolatedSession(session_mode="read-only")})
    opts = Options(acp_agents={"claude": spec, "agy": spec})
    app = build_app(opts, {}, root / "desk.db", local_codex(root), listen=True)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=f"http://127.0.0.1:{DEFAULT_PORT}/api/",
            headers={"X-Flume-Client": "1"},
        ) as http,
    ):
        yield http


async def register(directory: Path, *agents: str, bind: bool = False) -> ProjectTask:
    paths = Toolchain(
        path=f"{directory / 'project tools'}:{os.environ['PATH']}",
        virtual_env="fixture venv",
        conda_prefix="fixture conda",
    )
    data = Register(
        request=uid(), thread=ORIGIN, directory=str(directory), agents=list(agents), new_thread=bind, toolchain=paths
    )
    response = await asyncio.to_thread(control, DEFAULT_PORT, data)
    assert response.directory == str(directory) and response.project
    return ProjectTask(id=data.request, thread=ORIGIN, project=response.project)


async def pending(task: ProjectTask) -> Permission:
    async with asyncio.timeout(4):
        while True:
            snapshot = await asyncio.to_thread(control, DEFAULT_PORT, Inspect(thread=ORIGIN, request=task.id))
            if snapshot.pending:
                assert len(snapshot.pending) == 1 and snapshot.directory
                return snapshot.pending[0]
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("decision", ["approve", "reject", "cancel"])
async def test_project_tool_roundtrip(directory: Path, client: httpx.AsyncClient, decision: str) -> None:
    task = await register(directory, "claude")
    turn = await start(client, "project-tool", id=task.id, source_thread=ORIGIN, project=task.project)
    prompt = await pending(task)
    assert prompt.directory == str(directory) and prompt.request == task.id
    assert prompt.action == "Run fixture-tool" and "sensitive diagnostic" not in prompt.details
    visible = (await client.get(f"turns/{task.id}")).text
    assert str(directory) not in visible and prompt.id not in visible and "fixture-tool" not in visible
    assert not (await asyncio.to_thread(control, DEFAULT_PORT, Inspect(thread=OTHER))).pending
    answer = Decide(thread=ORIGIN, permission=prompt.id, allow=decision == "approve")
    with pytest.raises(RuntimeError, match="授权已处理"):
        await asyncio.to_thread(control, DEFAULT_PORT, answer.model_copy(update={"thread": OTHER}))
    if decision == "cancel":
        assert (await client.post(f"turns/{task.id}/cancel")).status_code == 200
    else:
        await asyncio.to_thread(control, DEFAULT_PORT, answer)
    done = await result(client, turn)
    if decision == "cancel":
        assert done.status == "cancelled"
    else:
        assert done.status == "completed" and done.answer == f"{'ran' if answer.allow else 'declined'}|{directory}"
    with pytest.raises(RuntimeError, match="授权已处理"):
        await asyncio.to_thread(control, DEFAULT_PORT, answer)
    info = await asyncio.to_thread(control, DEFAULT_PORT, Inspect(thread=ORIGIN, request=task.id))
    assert not info.pending and info.activity[0].tools == {"execute": 1}
    proof = directory / "proof"
    if answer.allow:
        assert await asyncio.to_thread(proof.read_text) == "project tools|fixture venv|fixture conda\n"
    else:
        assert not await asyncio.to_thread(proof.exists)
    # Same id returns the journaled result, even if the previous job was interrupted.
    assert (await start(client, "project-tool", id=task.id, source_thread=ORIGIN, project=task.project)) == done


async def test_project_cannot_be_selected_by_http_or_reused_in_another_directory(
    directory: Path, client: httpx.AsyncClient
) -> None:
    task = await register(directory, "claude")
    data = Ask(id=uid(), source_thread=ORIGIN, agent="claude", question="settings", project=task.project)
    invalid: list[dict[str, object]] = [
        {"cwd": str(directory)},
        {"env": {}},
        {"source_thread": None},
        {"project": "../"},
    ]
    for extra in invalid:
        assert (await client.post("turns", json={**data.model_dump(), **extra})).status_code == 422
    spoof = await start(client, "settings", source_thread=ORIGIN, project=task.project)
    failed = await result(client, spoof)
    assert failed.status == "failed" and "委托" in (failed.error or "")
    real = await start(client, "settings", source_thread=ORIGIN, project=task.project, id=task.id)
    assert (await result(client, real)).answer == f"/base/low|{directory}"
    other = await register(directory.parent, "claude")
    request = data.model_copy(update={"id": other.id, "session_id": real.session_id, "project": other.project})
    conflict = await client.post("turns", json=request.model_dump())
    assert conflict.status_code == 409 and conflict.json()["code"] == "project_mismatch"
    unscoped = await start(client, "settings")
    answer = (await result(client, unscoped)).answer
    assert answer.startswith("read-only/base/low|") and "flume-acp-" in answer


@pytest.mark.parametrize(("case", "detail"), [("oversize", "完整展示"), ("expired", "授权已过期")])
async def test_failed_approval_explains_interruption_without_exposing_operation(
    directory: Path, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, case: str, detail: str
) -> None:
    monkeypatch.setattr(projects, "_PERMISSION_SECONDS", 0)
    task = await register(directory, "agy")
    turn = await start(
        client, f"permission-{case}", agent="agy", id=task.id, source_thread=ORIGIN, project=task.project
    )
    done = await result(client, turn)
    assert done.status == "failed" and done.error and detail in done.error
    assert "可能已有改动" in done.error and "登录" not in done.error and "private title" not in done.error
    assert not (await asyncio.to_thread(control, DEFAULT_PORT, Inspect(thread=ORIGIN, request=task.id))).pending
    assert not (directory / "proof").exists()


async def test_launch_permissions_expire_and_cannot_be_replayed(
    directory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = projects.Projects(DEFAULT_PORT)
    async with service.listen():
        task = await register(directory, "claude")
        with pytest.raises(Problem, match="委托"):
            service.take(task, "agy")
        with pytest.raises(Problem, match="委托"):
            service.bind(task)
        run = service.take(task, "claude")
        with pytest.raises(Problem, match="委托"):
            service.take(task, "claude")
        monkeypatch.setattr(projects, "_PERMISSION_SECONDS", 0)
        assert not await run.confirm("test", "details")
        assert not run.pending
        service.launches[task.id].expires = 0
        with pytest.raises(Problem, match="过期"):
            service.take(task, "claude")


async def test_switching_between_web_and_codex_rebuilds_recent_history(
    directory: Path, client: httpx.AsyncClient
) -> None:
    opening = await register(directory, "claude")
    first = await start(client, "first turn", source_thread=ORIGIN, project=opening.project, id=opening.id)
    assert (await result(client, first)).answer.endswith(f"|{directory}")
    web = await start(client, "web follow-up", target="web", session_id=first.session_id)
    web_result = await result(client, web)
    assert "first turn" in web_result.answer and "flume-acp-" in web_result.answer.split("|")[-1]
    next_task = await register(directory, "claude")
    followup = await start(
        client,
        "check again",
        session_id=first.session_id,
        source_thread=ORIGIN,
        project=next_task.project,
        id=next_task.id,
    )
    finished = await result(client, followup)
    assert "web follow-up" in finished.answer and finished.answer.endswith(f"|{directory}")


async def test_native_codex_binding_is_separate_from_agent_and_checked_on_post(directory: Path) -> None:
    codex = local_codex(directory.parent)
    async with codex.projects.listen(), codex.connect() as rpc:
        task = await register(directory, "codex", bind=True)
        run = codex.projects.take(task, "codex")
        assert run.directory == directory
        thread = await rpc.create("native", ORIGIN, task=task)
        assert thread.id == CREATED
        with pytest.raises(Problem, match="委托"):
            await rpc.create("native", ORIGIN, task=task)
        post = await register(directory, "codex")
        with pytest.raises(Problem, match="消息不匹配"):
            await rpc.enqueue(thread.id, uid(), "explicit", task=post)
        assert await rpc.enqueue(thread.id, post.id, "explicit", task=post) == "q"
        with pytest.raises(Problem, match="委托"):
            await rpc.enqueue(thread.id, post.id, "explicit", task=post)
        wrong = await register(directory.parent, "codex")
        with pytest.raises(Problem, match="同一目录"):
            await rpc.enqueue(thread.id, wrong.id, "explicit", task=wrong)


async def test_project_discussion_and_direct_codex_permission(directory: Path, client: httpx.AsyncClient) -> None:
    opening = await register(directory, "claude", "agy", bind=True)
    topic = await discussion(client, "project checks", id=opening.id, source_thread=ORIGIN, project=opening.project)
    done = await wait_topic(client, topic, lambda t: t.rounds[-1].summary.status == "completed")
    replies = done.rounds[-1].posts[0].replies
    assert len(replies) == 2 and all(reply.text.endswith(f"|{directory}") for reply in replies)
    activity = await asyncio.to_thread(control, DEFAULT_PORT, Inspect(thread=ORIGIN, request=opening.id))
    assert sorted(a.agent for a in activity.activity) == ["agy", "claude"]
    post = await register(directory, "codex")
    path = f"topics/{opening.id}/posts"
    data = {"id": post.id, "to": "codex", "epoch": 1, "source_thread": ORIGIN, "question": "native-approval-case"}
    refused = await client.post(path, json={**data, "project": "0" * 64})
    assert refused.status_code == 409 and refused.json()["code"] == "project_mismatch"
    assert (await client.post(path, json={**data, "project": post.project})).status_code == 202
    prompt = await pending(post)
    assert "fixture-tool" in prompt.details and "native-turn" in prompt.details and prompt.agent == "codex"
    await asyncio.to_thread(control, DEFAULT_PORT, Decide(thread=ORIGIN, permission=prompt.id, allow=True))
    finished = await wait_topic(client, topic, lambda t: any(d.client_id == post.id for d in t.dialogue))
    assert all("fixture-tool" not in d.answer for d in finished.dialogue)


def test_interrupted_native_job_is_not_replayed(tmp_path: Path) -> None:
    database = tmp_path / "journal"
    store = Store(database)
    task = Ask(id=uid(), source_thread=ORIGIN, agent="claude", question="change", project="f" * 64)
    store.start(task)
    store.close()
    recovered = Store(database)
    try:
        turn = recovered.get(task.id)
        assert turn.status == "failed" and "可能已有改动" in (turn.error or "")
    finally:
        recovered.close()
