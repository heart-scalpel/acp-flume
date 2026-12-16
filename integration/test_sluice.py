"""Exercise Sluice admission, the real supervisor, Redis replay and persisted snapshots."""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from sluice import create_app
from sluice.core.config import Settings
from sluice.migrations import upgrade

from acp_flume import Card, Harness, Run
from acp_flume.sluice import agent_factory
from tests.models import Script, call, propose

HEADERS = {"traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"}


@pytest.fixture(scope="module")
def settings(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    config: Path = tmp_path_factory.mktemp("gateway") / "config.yaml"
    config.write_text("""
agents: [{name: default}]
deployment: {mode: single_instance}
database: {postgres_url: $FLUME_TEST_DATABASE}
logging: {level: WARNING}
""")
    upgrade(os.environ["FLUME_TEST_DATABASE"])
    return Settings(
        environment="test",
        app_config_path=str(config),
        platform_auth_mode="disabled",
        stream_bridge_redis_url=SecretStr(os.environ["FLUME_TEST_REDIS"]),
    )


@asynccontextmanager
async def gateway(settings: Settings, agent: Harness) -> AsyncIterator[AsyncClient]:
    app = create_app(settings, agent_factories={"default": agent_factory(agent)})
    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", headers=HEADERS) as client,
        ):
            yield client
    finally:
        # Sluice 0.1 creates two explicit Redis pools. The clients don't own those
        # pools, so close the test sockets after shutdown, before the loop exits.
        if bridge := getattr(app.state, "stream_bridge", None):
            await bridge._redis.connection_pool.aclose()
            await bridge._subscription_redis.connection_pool.aclose()


async def test_stream_replay_and_wait(settings: Settings) -> None:
    seen: list[str] = []

    @tool(response_format="content_and_artifact")
    async def lookup(runtime: ToolRuntime[Run]) -> tuple[str, Card]:
        """Look up an example."""
        turn = runtime.context.turn
        assert turn.user_id == "alice" and turn.zone_id is None and turn.session_id == "session"
        assert turn.allowed_tools is None
        seen.append(turn.query)
        return "internal observation", Card(tool_type="proof", tool_action="show", tool_result={"id": 17})

    model = Script(responses=[propose(call("lookup", "a")), AIMessage(content="结论"), AIMessage(content="second")])
    agent = Harness(model, tools=[lookup])
    request = {
        "session_id": "session",
        "platform_input": {"user_id": "alice", "query": "first"},
        "business_input": {"query": "ignored", "allowed_tools": []},
    }
    async with gateway(settings, agent) as client:
        assert (await client.get("/ready")).status_code == 200
        stream = await client.post("/api/runs/stream/default", json=request)
        assert stream.status_code == 200, stream.text
        assert "internal observation" not in stream.text
        frames = [
            dict(line.split(": ", 1) for line in frame.splitlines()) for frame in stream.text.strip().split("\n\n")
        ]
        assert [f["event"] for f in frames] == [
            "agent.started",
            "tool.called",
            "tool.result",
            "show_card",
            "message.delta",
            "message.completed",
            "agent.finished",
        ], stream.text
        data = [json.loads(f["data"]) for f in frames]
        assert data[1]["tool_call_id"] == data[2]["tool_call_id"] == "a"
        assert data[2]["success"] is True
        assert data[3]["tool_result"] == {"id": 17}
        stored = await client.get(stream.headers["content-location"])
        assert stored.status_code == 200
        row = stored.json()
        assert row["status"] == "success"
        output = row["output"]
        assert output["content"] == data[4]["delta"] == data[5]["output"]["content"] == "结论"
        assert output["effects"] == data[5]["output"]["effects"]
        assert output["effects"][0]["data"]["tool_result"] == {"id": 17}
        assert output["usage"]["tool_calls"] == 1
        replay = await client.get(f"/api/runs/{row['run_id']}/stream", headers={"Last-Event-ID": frames[2]["id"]})
        assert replay.status_code == 200
        assert replay.text == stream.text[stream.text.index("id: " + frames[3]["id"]) :]
        assert seen == ["first"]
        wait = await client.post(
            "/api/runs/wait/default",
            json={"session_id": "session", "platform_input": {}, "business_input": {"query": "second"}},
        )
        assert wait.status_code == 200
        assert wait.json()["status"] == "success"
        assert wait.json()["output"]["content"] == "second"
        bad = await client.post("/api/runs/wait/default", json={"platform_input": {"query": 42}, "business_input": {}})
        assert bad.status_code == 200
        assert bad.json()["status"] == "error"
        assert bad.json()["output"] is None
        assert len(model.prompts) == 3


async def test_run_can_be_cancelled_and_session_reused(settings: Settings) -> None:
    started, stopped = asyncio.Event(), asyncio.Event()
    run_id = ""

    @tool
    async def read(runtime: ToolRuntime[Run]) -> str:
        """A slow asynchronous read."""
        nonlocal run_id
        run_id = runtime.context.turn.run_id
        try:
            started.set()
            await asyncio.Event().wait()
            return "unreachable"
        finally:
            stopped.set()

    agent = Harness(Script(responses=[propose(call("read", "r")), AIMessage(content="ok")]), tools=[read])
    body = {"session_id": "cancel-test", "platform_input": {"query": "go"}, "business_input": {}}
    async with gateway(settings, agent) as client, asyncio.timeout(10):
        running = asyncio.create_task(client.post("/api/runs/wait/default", json=body))
        await started.wait()
        busy = await client.post("/api/runs/wait/default", json=body)
        assert busy.status_code == 409
        cancel = await client.post(f"/api/runs/{run_id}/cancel")
        assert cancel.status_code in {200, 202}
        response = await running
        assert response.status_code == 200
        assert response.json()["status"] == "interrupted"
        assert response.json()["output"] is None
        await stopped.wait()
        again = await client.post("/api/runs/wait/default", json=body)
        assert again.json()["output"]["content"] == "ok"
