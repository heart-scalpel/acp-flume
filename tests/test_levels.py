"""Verify preferences across the HTTP, SQLite and real stdio boundaries."""

import asyncio
from pathlib import Path

import httpx
import pytest

from server.config import Options
from server.desk.models import Agent, HarnessCatalog, Session, Strength, Workspace, uid
from tests.desk_server import level_peer
from tests.test_acp import agent
from tests.test_desk import discussion, result, serve, start, wait_topic


@pytest.fixture(autouse=True)
def local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))


async def catalog(client: httpx.AsyncClient, name: str) -> HarnessCatalog:
    response = await client.get(f"harnesses/{name}")
    assert response.status_code == 200 and "sensitive" not in response.text
    return HarnessCatalog.model_validate_json(response.content)


async def choose(
    client: httpx.AsyncClient,
    name: str,
    options: HarnessCatalog,
    level: Strength | None,
    previous: Strength | None = None,
) -> Agent:
    response = await client.post(
        f"harnesses/{name}", json={"catalog_id": options.id, "level": level, "previous": previous}
    )
    assert response.status_code == 200, response.text
    return Agent.model_validate_json(response.content)


async def test_discovery_is_single_flight_and_opus_never_switches(tmp_path: Path) -> None:
    trace = tmp_path / "changes"
    peer = level_peer("claude", trace=trace)
    async with serve(tmp_path, Options(acp_agents={"claude": peer, "unconfigured": agent()})) as client:
        a, b = await asyncio.gather(catalog(client, "claude"), catalog(client, "claude"))
        assert a == b and a.locked and not a.choices
        assert a.native.model == "auto/claude-opus-5-5[1m]" and a.native.reasoning_effort == "default"
        missing = await catalog(client, "unconfigured")
        assert not missing.choices and not missing.native.model and not missing.native.level
        path = "harnesses/claude"
        assert (await client.get("harnesses/disabled")).status_code == 422
        for level in ("fast", "balanced", "deep", "unknown"):
            data = {"catalog_id": a.id, "level": level, "previous": None}
            assert (await client.post(path, json=data)).status_code == 422
        assert (await client.post(path, json={"model": "override", "level": "fast"})).status_code == 422
        assert trace.read_text().splitlines() == ["new"]
        turn = await result(client, await start(client, "settings"))
        assert turn.status == "completed" and turn.actual == a.native and not turn.preset
        assert trace.read_text().splitlines() == ["new", "new", "prompt"]

    # A session reporting another family cannot be mislabeled as Opus or receive a prompt.
    trace.unlink()
    async with serve(tmp_path, Options(acp_agents={"claude": level_peer("agy", trace=trace)})) as client:
        assert (await client.get("harnesses/claude")).status_code == 409
        failed = await result(client, await start(client, "do not send"))
        assert failed.status == "failed" and failed.error and "Opus" in failed.error
        assert trace.read_text().splitlines() == ["new", "new"]


async def test_independent_defaults_rebuild_only_on_change_and_survive_restart(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        choices = await catalog(client, "agy")
        assert [(p.model, p.reasoning_effort) for p in choices.choices] == [
            ("gemini-4-hydrogen", "low"),
            ("gemini-4-carbon", "medium"),
            ("gemini-4-neon", "xhigh"),
        ]
        first = await choose(client, "agy", choices, "fast")
        assert first == await choose(client, "agy", choices, "fast")
        assert first.preset == choices.choices[0]
        for key, previous in ((uid(), "fast"), (choices.id, None)):
            stale = {"catalog_id": key, "previous": previous, "level": "balanced"}
            assert (await client.post("harnesses/agy", json=stale)).status_code == 409
        assert (
            await client.post("turns", json={"id": uid(), "agent": "agy", "question": "x", "preset": None})
        ).status_code == 422
        web = await result(client, await start(client, "settings", agent="agy"))
        assert web.answer.startswith("/gemini-4-hydrogen/low|") and web.actual and web.actual.level == "fast"
        assert web.preset == first.preset
        repeat = await result(client, await start(client, "recall", agent="agy", session_id=web.session_id))
        assert repeat.answer == web.answer
        await choose(client, "agy", choices, "balanced", "fast")
        changed = await result(client, await start(client, "next", agent="agy", session_id=web.session_id))
        assert changed.actual and changed.actual.level == "balanced"
        assert "本会话近期问答摘录" in changed.answer and "settings" in changed.answer
        assert changed.answer.split("|")[-1] != web.answer.split("|")[-1]
        original = await client.post("turns", json=web.request.model_dump())
        assert original.json()["actual"] == web.actual.model_dump()

    async with serve(tmp_path) as client:
        workspace = Workspace.model_validate_json((await client.get("workspace")).content)
        assert {a.name: a.preset for a in workspace.agents} == {
            "claude": None,
            "agy": choices.choices[1],
            "codex": None,
        }
        session = Session.model_validate_json((await client.get(f"sessions/{web.session_id}")).content)
        assert [t.actual.level for t in session.turns if t.actual] == ["fast", "fast", "balanced"]
        live = await result(client, await start(client, "settings", agent="agy"))
        assert live.answer.startswith("/gemini-4-carbon/medium|")
        await choose(client, "agy", choices, None, "balanced")
        reset = await result(client, await start(client, "settings", agent="agy"))
        assert reset.answer.startswith("/gemini-4-neon/high|") and not reset.preset


async def test_running_single_and_group_freeze_settings_while_saving_next_default(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        options = await catalog(client, "agy")
        await choose(client, "agy", options, "fast")
        ongoing = await start(client, "live discussion", agent="agy")
        topic = await discussion(client)
        assert ongoing.status == "running" and ongoing.preset == options.choices[0]
        await choose(client, "agy", options, "deep", "fast")
        done = await result(client, ongoing)
        assert done.actual and done.actual.level == "fast"
        complete = await wait_topic(
            client, topic, lambda t: all(r.status == "completed" for r in t.rounds[0].posts[0].replies)
        )
        claude, agy = complete.rounds[0].posts[0].replies
        assert claude.actual and not claude.preset and claude.actual.reasoning_effort == "default"
        assert agy.actual and agy.actual.level == "fast"
        next_turn = await result(client, await start(client, "settings", agent="agy"))
        assert next_turn.actual and next_turn.actual.level == "deep"
        assert next_turn.answer.startswith("/gemini-4-neon/xhigh|")


async def test_stale_effort_blocks_before_prompt_and_missing_options_are_not_offered(tmp_path: Path) -> None:
    trace, flag = tmp_path / "log", tmp_path / "limited"
    opts = Options(acp_agents={"agy": level_peer("agy", trace=trace, limited=flag)})
    async with serve(tmp_path, opts) as client:
        choices = await catalog(client, "agy")
        await choose(client, "agy", choices, "deep")
        assert "prompt" not in trace.read_text()
        flag.touch()
        failure = await result(client, await start(client, "settings", agent="agy"))
        assert failure.status == "failed" and failure.actual is None and failure.error and "未发送" in failure.error
        assert "prompt" not in trace.read_text()
    async with serve(tmp_path, opts) as client:
        assert not (await catalog(client, "agy")).choices
        await choose(client, "agy", choices, None, "deep")
        turn = await result(client, await start(client, "settings", agent="agy"))
        assert turn.status == "completed" and turn.actual and turn.actual.reasoning_effort == "high"


async def test_native_configuration_update_is_reported_in_the_answer(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        turn = await result(client, await start(client, "update-config", agent="agy"))
        assert turn.actual and turn.actual.reasoning_effort == "low" and turn.actual.level is None


async def test_changed_report_reopens_with_the_saved_preset_on_the_next_call(tmp_path: Path) -> None:
    async with serve(tmp_path) as client:
        catalog_ = await catalog(client, "agy")
        await choose(client, "agy", catalog_, "deep")
        turn = await result(client, await start(client, "update-config", agent="agy"))
        assert turn.preset and turn.preset.level == "deep"
        assert turn.actual and turn.actual.reasoning_effort == "low" and turn.actual.level is None
        following = await result(client, await start(client, "next", agent="agy", session_id=turn.session_id))
        assert following.status == "completed" and "本会话近期问答摘录" in following.answer
        assert following.actual and following.actual.level == "deep"
