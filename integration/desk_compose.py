"""Opt-in Compose smoke test using isolated volumes, real Codex, a local model and stdio ACP peers."""

import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from integration.conftest import HEADERS
from server.desk.codex import Codex
from server.desk.models import Exchange, HarnessCatalog, Topic, uid
from server.desk.projects import Snapshot
from server.stack.manage import _wait
from tests.codex_peer import OTHER
from tests.desk_server import local_codex
from tests.test_desk import discussion, wait_topic

pytest_plugins = ["integration.desk_codex"]
ROOT = Path(__file__).resolve().parents[1]
DOCKER_CONFIG = os.environ.get("DOCKER_CONFIG", str(Path.home() / ".docker"))


def _ports() -> tuple[int, int]:
    with socket.socket() as a, socket.socket() as b:
        a.bind(("127.0.0.1", 0))
        b.bind(("127.0.0.1", 0))
        return a.getsockname()[1], b.getsockname()[1]


@pytest.fixture
def stack(tmp_path: Path, local_model: list[bytes]) -> Iterator[tuple[int, int, dict[str, str]]]:
    assert not local_model and os.environ["CODEX_HOME"] == str(tmp_path)
    port, api = _ports()
    name = "flume-test-" + secrets.token_hex(6)
    config = tmp_path / "routes.yaml"
    peer = {
        "command": sys.executable,
        "args": [str(ROOT / "tests/stdio_peer.py"), "literal argument"],
        "description": "Local test peer",
        "timeout_seconds": 30,
        "env": {"EXPLICIT": "$TEST_LITERAL"},
    }
    config.write_text(
        json.dumps(
            {
                "default_agent": "claude",
                "agents": [{"name": "claude"}, {"name": "agy"}, {"name": "codex", "timeout_seconds": 35}],
                "extensions": {
                    "acp_agents": {
                        "claude": peer,
                        "codex": {**peer, "timeout_seconds": 1.1},
                        "agy": {
                            **peer,
                            "env": {"EXPLICIT": "$TEST_LITERAL", "TEST_HARNESS": "agy", "EFFORT_ID": "custom"},
                        },
                    }
                },
                "database": {"postgres_url": "$FLUME_DATABASE_URL"},
            }
        )
    )
    env = {
        **os.environ,
        "DOCKER_CONFIG": DOCKER_CONFIG,
        "COMPOSE_PROJECT_NAME": name,
        "FLUME_STACK_DIR": str(tmp_path / "stack"),
        "FLUME_STACK_IMAGE": name + ":local",
        "FLUME_POSTGRES_PASSWORD": secrets.token_hex(24),
        "SLUICE_APP_CONFIG_PATH": str(config),
        "TEST_LITERAL": "$literal",
        "DESK_PORT": str(port),
        "UVICORN_PORT": str(api),
    }
    manage = [sys.executable, "-m", "server.stack.manage"]
    compose = ["docker", "compose", "-p", name, "-f", "compose.stack.yaml"]
    try:
        subprocess.run([*manage, "up"], env=env, cwd=ROOT, check=True, timeout=300)
        assert (tmp_path / "stack/desk.port").read_text() == str(port)
        assert "$literal" not in (tmp_path / "stack/public.env").read_text()
        yield port, api, env
    finally:
        subprocess.run([*manage, "down"], env=env, cwd=ROOT, check=True, timeout=90)
        subprocess.run([*compose, "down", "-v"], env=env, cwd=ROOT, check=True, timeout=90)
        subprocess.run(["docker", "image", "rm", name + ":local"], env=env, check=False, timeout=30)


def project_skill(port: int, env: dict[str, str]) -> None:
    directory = Path(env["CODEX_HOME"]) / "project with spaces"
    tools = directory / "bin"
    tools.mkdir(parents=True)
    executable = tools / "fixture-tool"
    executable.write_text("#!/bin/sh\necho project\n")
    executable.chmod(0o700)
    caller = {
        **env,
        "CODEX_THREAD_ID": uid(),
        "FLUME_DESK_MODE": "auto",
        "PATH": f"{tools}:{env['PATH']}",
        "VIRTUAL_ENV": str(directory),
        "CONDA_PREFIX": "conda",
    }

    def skill(*args: str) -> bytes:
        return subprocess.run(
            [str(ROOT / "skills/acp-flume/scripts/flume"), "--port", str(port), *args],
            input=b"project-tool\n",
            cwd=directory,
            env=caller,
            stdout=subprocess.PIPE,
            timeout=25,
            check=True,
        ).stdout

    turn = json.loads(skill("ask", "claude"))
    assert turn["status"] == "awaiting_permission"
    snapshot = Snapshot.model_validate_json(skill("pending", turn["turn_id"]))
    assert len(snapshot.pending) == 1 and snapshot.directory == str(directory)
    assert json.loads(skill("approve", snapshot.pending[0].id))["allowed_once"]
    done = json.loads(skill("wait", turn["turn_id"]))
    assert done["answer"] == f"ran|{directory}" and done["activity"][0]["tools"] == {"execute": 1}
    assert (directory / "proof").read_text() == f"project|{directory}|conda\n"


async def test_compose_round_trip(stack: tuple[int, int, dict[str, str]], local_model: list[bytes]) -> None:
    port, api, env = stack
    await asyncio.to_thread(project_skill, port, env)
    async with (
        httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}/api/", headers={"X-Flume-Client": "1"}, trust_env=False, timeout=30
        ) as web,
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{api}", headers=HEADERS, trust_env=False, timeout=30) as gateway,
    ):
        for client, url in [(web, "workspace"), (gateway, "/ready")]:
            assert (await client.get(url, headers={"Origin": "http://elsewhere.invalid"})).status_code == 403
            assert (await client.get(url, headers={"Host": "elsewhere.invalid"})).status_code == 403
        response = await gateway.post(
            "/api/runs/stream/claude",
            json={"platform_input": {"query": "gateway-ok"}, "business_input": {}},
        )
        assert response.status_code == 200 and "event: agent.finished" in response.text, response.text[:500]
        row_url = response.headers["content-location"]
        saved = (await gateway.get(row_url)).json()
        assert saved["status"] == "success" and saved["output"]["content"].startswith("gateway-ok|")

        # Gateway direct calls skip the desk queue and renew inside the route's own time budget.
        extended = await gateway.post(
            "/api/runs/stream/codex",
            json={"platform_input": {"query": "progress-tool"}, "business_input": {}},
        )
        assert extended.status_code == 200 and "event: agent.finished" in extended.text
        record = (await gateway.get(extended.headers["content-location"])).json()
        assert record["status"] == "success" and record["output"]["content"].startswith("progress-tool|")

        key = uid()
        turn = await web.post("turns", json={"id": key, "agent": "claude", "question": "sleep"})
        assert turn.status_code == 202
        async with asyncio.timeout(10):
            while True:
                preview = Exchange.model_validate_json((await web.get(f"turns/{key}")).content)
                if preview.answer == "working":
                    break
                assert preview.status == "running"
                await asyncio.sleep(0.1)
        assert (await web.post(f"turns/{key}/cancel")).json()["status"] == "cancelled"

        # The host, transport and HTTP work journal must preserve the same failure and request ID.
        failed = {"id": uid(), "agent": "codex", "question": "sleep"}
        assert (await web.post("turns", json=failed)).status_code == 202
        expired = Exchange.model_validate_json((await web.get(f"turns/{failed['id']}?wait=true")).content)
        assert expired.status == "failed" and expired.error and "进展超时" in expired.error
        assert "登录" not in expired.error and not expired.answer
        duplicate = Exchange.model_validate_json((await web.post("turns", json=failed)).content)
        assert duplicate == expired
        assert (await web.post("turns", json={**failed, "question": "new"})).status_code == 409
        progress = {"id": uid(), "agent": "codex", "question": "progress-tool"}
        assert (await web.post("turns", json=progress)).status_code == 202
        finished = Exchange.model_validate_json((await web.get(f"turns/{progress['id']}?wait=true")).content)
        assert finished.status == "completed" and finished.answer.startswith("progress-tool|")

        catalog = HarnessCatalog.model_validate_json((await web.get("harnesses/agy")).content)
        assert [p.level for p in catalog.choices] == ["fast", "balanced", "deep"]
        changed = await web.post(
            "harnesses/agy", json={"catalog_id": catalog.id, "previous": None, "level": "balanced"}
        )
        assert changed.status_code == 200 and changed.json()["preset"] == catalog.choices[1].model_dump()
        topic = await discussion(web, "sleep")
        started = await wait_topic(web, topic, lambda t: t.rounds[0].brief == "injected")
        assert started.info.thread and not local_model
        tid = started.info.thread.id
        async with Codex().connect() as desktop:
            assert await desktop.resume(tid)
            answer = await desktop.call(
                "turn/start",
                threadId=tid,
                clientUserMessageId=uid(),
                input=[{"type": "text", "text": "desktop-question"}],
            )
            assert isinstance(answer, dict)
            await desktop.finish(tid, answer["turn"]["id"])
            mirrored = await wait_topic(
                web, topic, lambda t: len(t.dialogue) == 1 and t.dialogue[0].status == "completed"
            )
            assert mirrored.dialogue[0].question == "desktop-question" and len(local_model) == 1
            posts = f"topics/{topic.info.id}/posts"
            note = {"id": uid(), "to": "codex", "question": "web-question", "epoch": 1}
            for _ in range(2):
                assert (await web.post(posts, json=note)).status_code == 202
            await wait_topic(web, topic, lambda t: len(t.dialogue) == 2 and t.dialogue[-1].status == "completed")
            assert len(local_model) == 2 and b"web-question" in local_model[-1]
            revision = {"id": uid(), "to": "all", "question": "final-brief", "epoch": 1}
            assert (await web.post(posts, json=revision)).status_code == 202
            # Prove the container can supply every pending reference without
            # closing the user's desktop thread or adding silent model turns.
            done = await wait_topic(web, topic, lambda t: t.info.state == "completed")
            assert not await desktop.queued(tid)
            async with Codex().connect() as reader:
                assert not await reader.resume(tid)
        assert done.info.thread == started.info.thread and len(done.dialogue) == len(local_model) == 3
        final = done.rounds[-1]
        assert final.brief == "attached"
        assert len(final.posts[0].replies) == 2 and all(r.sync == "attached" for r in final.posts[0].replies)
        agy = next(r for r in final.posts[0].replies if r.agent == "agy")
        assert agy.preset == catalog.choices[1] and agy.actual and agy.actual.level == "balanced"
        assert final.summary.turn_id == done.dialogue[-1].id and done.dialogue[-1].answer == "Flume OK"
        assert f"127.0.0.1:{port}/#topic/".encode() in local_model[-1]
        # Replies can themselves contain quoted JSON and line breaks. Verify
        # the decoded reference bodies actually received by the model.
        prompt = json.loads(local_model[-1])["input"][-1]["content"][0]["text"]
        assert prompt == done.dialogue[-1].question
        records = [json.loads(line) for line in prompt.splitlines() if line.startswith("{")]
        assert len(records) == 3 and records[0]["原文"] == "final-brief"
        for reply in final.posts[0].replies:
            assert sum(ref["原文"] == reply.text and ref["来源"] == reply.agent for ref in records) == 1
            assert "desktop-question" in reply.text and "web-question" in reply.text

        items = [{"kind": "session", "id": finished.session_id}, {"kind": "topic", "id": topic.info.id}]
        active = await web.post("archive", json={"items": items, "archived": True})
        assert active.status_code == 200 and not active.json()["topics"]
        assert all(s["id"] != finished.session_id for s in active.json()["sessions"])

        await asyncio.to_thread(
            subprocess.run,
            ["docker", "compose", "-f", "compose.stack.yaml", "restart", "desk", "gateway"],
            env=env,
            cwd=ROOT,
            check=True,
            timeout=90,
        )
        await asyncio.to_thread(_wait, port, api, None)
        archived = (await web.get("archive")).json()
        assert [s["id"] for s in archived["sessions"]] == [finished.session_id]
        assert [t["id"] for t in archived["topics"]] == [topic.info.id]
        restored = Topic.model_validate_json((await web.get(f"topics/{topic.info.id}")).content)
        assert restored.info.thread == done.info.thread and restored.dialogue == done.dialogue
        question = {"id": uid(), "to": "agy", "question": "after restart", "epoch": 2}
        assert (await web.post(posts, json=question)).status_code == 202
        answered = await wait_topic(web, topic, lambda t: t.rounds[-1].posts[-1].replies[0].sync == "injected")
        last = answered.rounds[-1].posts[-1]
        assert last.reading and not last.reading.omitted and len(last.replies) == 1
        assert last.replies[0].agent == "agy" and "综合" in last.replies[0].text
        assert last.replies[0].actual == agy.actual and last.replies[0].preset == agy.preset
        assert "c:" + done.dialogue[-1].id in last.reading.included
        assert "a:" + final.posts[0].replies[0].id in last.reading.included
        assert len(local_model) == 3 and answered.dialogue == done.dialogue
        assert not (await web.get("workspace")).json()["topics"]
        visible = await web.post("archive", json={"items": items, "archived": False})
        assert visible.status_code == 200 and visible.json()["topics"][0]["id"] == topic.info.id
        assert any(s["id"] == finished.session_id for s in visible.json()["sessions"])
        assert Exchange.model_validate_json((await web.get(f"turns/{key}")).content).status == "cancelled"
        assert (await gateway.get(row_url)).json()["output"] == saved["output"]
        assert (await web.get("threads")).status_code == 200 and len(local_model) == 3

        # A shell-only override must reach the live worker even though no
        # public route, image, config file or Compose service has changed.
        state = Path(env["FLUME_STACK_DIR"])
        public = (state / "public.env").read_bytes()
        original = (state / "run").read_text()
        offline = local_codex(Path(env["CODEX_HOME"])).executable
        assert offline
        await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-m", "server.stack.manage", "up"],
            env={**env, "FLUME_CODEX_PATH": offline},
            cwd=ROOT,
            check=True,
            timeout=120,
        )
        selected = await web.get("threads", params={"q": "交互"})
        assert selected.status_code == 200 and [t["id"] for t in selected.json()["items"]] == [OTHER]
        assert (state / "public.env").read_bytes() == public
        assert (state / "run").read_text() != original
