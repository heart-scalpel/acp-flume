"""Verify actual ACP stdin, the Codex queue and SQLite recovery, not just the topic projection."""

import hashlib
import json
import time
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from acp_flume.acp import MAX_PROMPT_CHARS
from server.config import Options
from server.desk.models import Dispatch, Note, Post, Reply, Round, Topic, TopicInfo, uid
from server.desk.public_record import prepare
from tests.codex_peer import CREATED, ORIGIN, OTHER
from tests.test_acp import agent
from tests.test_desk import discussion, methods, result, serve, start, wait_topic


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))


def reviewers(root: Path) -> Options:
    options = Options(acp_agents={"claude": agent(timeout=10), "agy": agent(timeout=10)})
    for name, spec in options.acp_agents.items():
        spec.env["TEST_PROMPTS"] = SecretStr(str(root / f"{name}.jsonl"))
    return options


def prompts(root: Path, name: str) -> list[str]:
    received: list[str] = []
    for line in (root / f"{name}.jsonl").read_text().splitlines():
        text = json.loads(line)
        if text != "private-never-share":
            role, text = text.split("\n\n", 1)
            assert role.startswith(f"ACP Flume 讨论成员：{name}。") and "代写" in role
            assert "能核对的依据" in role and "加粗" not in role
            assert "双方的关键前提" in role and "改变它的证据" in role
        received.append(text)
    return received


async def publish(web: httpx.AsyncClient, topic: Topic, to: str, text: str, **kwargs: str | bool) -> Topic:
    data = {"id": uid(), "epoch": len(topic.rounds), "question": text, "to": to, **kwargs}
    response = await web.post(f"topics/{topic.info.id}/posts", json=data)
    assert response.status_code == 202, response.text
    return Topic.model_validate_json(response.content)


async def test_open_chat_matches_originals_after_a_lost_ack_and_preserves_late_replies(tmp_path: Path) -> None:
    options = reviewers(tmp_path)
    async with serve(tmp_path, options) as web:
        topic = await discussion(web, "先完成常规综合")
        done = await wait_topic(web, topic, lambda t: t.info.state == "completed")
        assert done.info.thread
        (tmp_path / f"{done.info.thread.id}.open").touch()
        (tmp_path / "drop-queue").touch()
        await publish(web, done, "all", "只读本轮公开原文", context="第二轮简报")
        final = await wait_topic(web, topic, lambda t: len(t.rounds) == 2 and t.info.state == "completed")
        rnd = final.rounds[-1]
        assert not final.info.error and not final.waiting and len(final.dialogue) == 2
        assert rnd.summary.bundle and rnd.brief == "attached"
        assert all(reply.sync == "attached" for reply in rnd.posts[0].replies)
        assert "先完成常规综合" not in final.dialogue[-1].question
        received = json.loads((tmp_path / "received.jsonl").read_text().splitlines()[-1])
        item = received["params"]["input"][0]
        span = item["text_elements"][0]["byteRange"]
        raw = item["text"].encode()
        assert span["end"] == len(raw)
        assert "第二轮简报" in raw[span["start"] :].decode()
        assert raw[span["start"] :].decode().count('"提问序号":1') == 3
        assert "第二轮简报" not in raw[: span["start"]].decode()
        await publish(web, final, "agy", "晚到的追问")
        late = await wait_topic(
            web, topic, lambda t: bool(t.waiting) and t.rounds[-1].posts[-1].replies[0].status == "completed"
        )
        assert late.rounds[-1].posts[-1].replies[0].sync == "pending"
        assert methods(tmp_path).count("thread/queue/add") == 2
        (tmp_path / "drop-queue").unlink()
        await publish(web, final, "codex", "请看最后一条")
        interjected = await wait_topic(web, topic, lambda t: len(t.dialogue) == 3)
        assert interjected.rounds[-1].posts[-2].replies[0].sync == "attached"
        assert "晚到的追问" in interjected.dialogue[-1].question
        assert "第二轮简报" not in interjected.dialogue[-1].question
        assert interjected.rounds[-1].summary.turn_id == rnd.summary.turn_id
    async with serve(tmp_path, options) as web:
        restored = await wait_topic(web, topic, lambda t: t.info.state == "completed")
        assert len(restored.dialogue) == 3 and not restored.waiting
    assert methods(tmp_path).count("thread/queue/add") == 3


async def test_edited_desktop_queue_never_confirms_missing_originals(tmp_path: Path) -> None:
    async with serve(tmp_path, reviewers(tmp_path)) as web:
        topic = await discussion(web, "第一轮")
        done = await wait_topic(web, topic, lambda t: t.info.state == "completed")
        assert done.info.thread
        (tmp_path / f"{done.info.thread.id}.open").touch()
        (tmp_path / "edit-queue").touch()
        await publish(web, done, "all", "第二轮")
        mismatch = await wait_topic(web, topic, lambda t: bool(t.info.error))
        assert mismatch.info.state == "failed" and mismatch.rounds[-1].brief == "unknown"
        assert all(r.sync == "unknown" for r in mismatch.rounds[-1].posts[0].replies)
        assert (await web.post(f"topics/{topic.info.id}/retry")).status_code == 409
        assert methods(tmp_path).count("thread/queue/add") == 2


async def test_same_public_input_no_private_data_no_uninvited_reply(tmp_path: Path) -> None:
    options = reviewers(tmp_path)
    async with serve(tmp_path, options) as web:
        private = await start(web, "private-never-share")
        assert (await result(web, private)).status == "completed"
        topic = await discussion(web, "共同问题", context="最初的共同简报", source_thread=ORIGIN)
        done = await wait_topic(web, topic, lambda t: t.info.state == "completed")
        assert len(done.dialogue) == 1
        log = [json.loads(line) for line in (tmp_path / "topic-log.jsonl").read_text().splitlines()]
        summary = next(row["params"]["input"][0]["text"] for row in log if row["method"] == "thread/queue/add")
        assert "120 字内" in summary and "加粗" not in summary
        assert "「结论要点」" in summary and "逐字照抄" in summary and "claude、agy 之一" in summary
        assert "不写「某成员支持或认为」" in summary and "转述成员说过什么不算核实" in summary
        assert all(label in summary for label in ("依据：", "分歧：", "改判：", "成员名#提问序号", "证据不足写未核实"))
        records = [
            json.loads(row["params"]["items"][0]["content"][0]["text"].split("\n", 1)[1])
            for row in log
            if row["method"] == "thread/inject_items"
        ]
        assert {r["助手"]: r["提问序号"] for r in records if "助手" in r} == {"claude": 1, "agy": 1}
        await publish(web, done, "none", "范围改为只确认清单。引用 @claude", change=True)
        quiet = await wait_topic(web, topic, lambda t: t.rounds[0].posts[-1].notice == "injected")
        note = quiet.rounds[0].posts[-1]
        assert not note.replies and not note.dispatch and len(quiet.dialogue) == 1
        assert len(prompts(tmp_path, "agy")) == 1 and len(prompts(tmp_path, "claude")) == 2
        await publish(web, done, "reviewers", "分别互评")
        pair = await wait_topic(web, topic, lambda t: all(r.sync == "injected" for r in t.rounds[0].posts[-1].replies))
        packet = prompts(tmp_path, "agy")[-1]
        assert packet == prompts(tmp_path, "claude")[-1]
        assert all(
            s in packet for s in ("最初的共同简报", "claude 的独立意见", "agy 的独立意见", "本轮综合完成", "只确认清单")
        )
        assert "private-never-share" not in packet and "查看实时讨论" not in packet
        reading = pair.rounds[0].posts[-1].reading
        assert reading and not reading.omitted and reading.scope == note.request.id
        assert reading.digest == hashlib.sha256(packet.encode()).hexdigest()
        assert len(reading.included) == 5
        assert methods(tmp_path).count("thread/queue/add") == 1
    # Add a completed native Codex turn while there is no browser or watcher.
    with (tmp_path / f"{CREATED}.jsonl").open("a") as file:
        print(
            json.dumps(
                {
                    "id": uid(),
                    "status": "completed",
                    "startedAt": int(time.time()),
                    "completedAt": int(time.time()),
                    "items": [
                        {"type": "userMessage", "content": [{"type": "text", "text": "桌面原话"}]},
                        {"type": "agentMessage", "phase": "commentary", "text": "不得发送的中间过程"},
                        {"type": "agentMessage", "phase": "final_answer", "text": "桌面最终回答"},
                    ],
                }
            ),
            file=file,
        )
    async with serve(tmp_path, options) as web:
        await publish(web, topic, "agy", "看得到吗？")
        final = await wait_topic(web, topic, lambda t: t.rounds[0].posts[-1].replies[0].sync == "injected")
        packet = prompts(tmp_path, "agy")[-1]
        assert "桌面原话" in packet and "桌面最终回答" in packet and "不得发送的中间过程" not in packet
        assert "本轮综合完成" in packet and "claude 的独立意见" in packet
        assert len(prompts(tmp_path, "claude")) == len(prompts(tmp_path, "agy")) == 3
        assert len(final.dialogue) == 2 and methods(tmp_path).count("thread/queue/add") == 1


async def test_delegate_pause_recover_two_real_cross_reviews_and_one_summary(tmp_path: Path) -> None:
    options = reviewers(tmp_path)
    pause = {"action": "pause", "id": uid(), "epoch": 1, "source_thread": ORIGIN}
    async with serve(tmp_path, options) as web:
        topic = await discussion(web, "请互评", hosted=True, source_thread=ORIGIN)
        endpoint = f"topics/{topic.info.id}/host"
        assert (await web.post(endpoint, json={**pause, "source_thread": OTHER})).status_code == 403
        assert (await web.post(endpoint, json={**pause, "epoch": 2})).status_code == 409
        assert (await web.post(endpoint, json=pause)).status_code == 202
        paused = await wait_topic(web, topic, lambda t: all(r.sync == "injected" for r in t.rounds[0].posts[0].replies))
        assert paused.rounds[0].host and paused.rounds[0].host.paused
        assert not paused.dialogue and paused.info.state == "collecting"
    async with serve(tmp_path, options) as web:
        await publish(web, topic, "none", "暂停时也能发布，不唤醒任何人")
        await wait_topic(web, topic, lambda t: t.rounds[0].posts[-1].notice == "injected")
        assert "thread/queue/add" not in methods(tmp_path)
        resume = {**pause, "id": uid(), "action": "resume"}
        for command in [resume, resume, pause]:
            response = await web.post(endpoint, json=command)
            assert response.status_code == 202 and not response.json()["rounds"][0]["host"]["paused"]
        final = await wait_topic(web, topic, lambda t: t.info.state == "completed")
        assert len(final.dialogue) == 3
        assert len([t for t in final.dialogue if "查看实时讨论" in t.question]) == 1
        assert methods(tmp_path).count("thread/start") == 1
        assert methods(tmp_path).count("thread/queue/add") == 3
        left, right = prompts(tmp_path, "claude"), prompts(tmp_path, "agy")
        assert left == right and len(left) == 3
        assert "主持第 1/2 次互评" in left[1] and "暂停时也能发布" in left[1]
        assert "主持第 2/2 次互评" in left[2] and "claude 的独立意见" in left[2]
        assert [p.stage for p in final.rounds[0].posts if p.stage] == [1, 1, 2, 2]
        for position, post in enumerate(final.rounds[0].posts, 1):
            for reply in post.replies:
                assert f"#{position} {reply.agent}（已收到）" in final.dialogue[-1].question
        await publish(web, final, "agy", "能看到其他成员和综合吗")
        await wait_topic(web, topic, lambda t: t.rounds[0].posts[-1].replies[0].sync == "injected")
        assert len(prompts(tmp_path, "agy")) == 4 and len(prompts(tmp_path, "claude")) == 3
        assert "本轮综合完成" in prompts(tmp_path, "agy")[-1]
        assert methods(tmp_path).count("thread/queue/add") == 3


async def test_host_skips_timed_out_reviewer_until_next_round(tmp_path: Path) -> None:
    options = reviewers(tmp_path)
    calls = tmp_path / "agy.log"
    options.acp_agents["agy"] = agent(timeout=1)
    options.acp_agents["agy"].env["TEST_CONFIG_LOG"] = SecretStr(str(calls))
    async with serve(tmp_path, options) as web:
        topic = await discussion(web, "sleep", hosted=True)
        done = await wait_topic(web, topic, lambda t: t.info.state == "completed")
        posts = done.rounds[0].posts
        missed = posts[0].replies[1]
        assert missed.status == "failed" and "超时" in (missed.error or "") and not missed.text
        assert calls.read_text().splitlines() == ["new", "prompt"]
        assert len(prompts(tmp_path, "claude")) == 3
        assert [r.agent for p in posts if p.stage for r in p.replies] == ["claude", "claude"]
        assert all("agy" not in p.request.question for p in posts if p.stage)
        assert len(done.dialogue) == 3 and "agy（缺席）" in done.dialogue[-1].question
        assert all("只点名 claude" in t.question and "agy" not in t.question for t in done.dialogue[:-1])
        assert "成员名只写 claude 之一" in done.dialogue[-1].question
        assert methods(tmp_path).count("thread/queue/add") == 3

        await publish(web, done, "all", "重新邀请")
        final = await wait_topic(web, topic, lambda t: len(t.rounds) == 2 and t.info.state == "completed")
        assert [r.status for r in final.rounds[-1].posts[0].replies] == ["completed", "completed"]
        assert calls.read_text().splitlines().count("prompt") == 2


@pytest.mark.parametrize("unavailable", [("agy",), ("claude", "agy")])
async def test_host_preserves_reviews_when_peers_fail_during_cross_review(
    tmp_path: Path, unavailable: tuple[str, ...]
) -> None:
    options = reviewers(tmp_path)
    async with serve(tmp_path, options) as web:
        topic = await discussion(web, "先独立评审", hosted=True)
        endpoint = f"topics/{topic.info.id}/host"
        assert (await web.post(endpoint, json={"id": uid(), "epoch": 1, "action": "pause"})).status_code == 202
        paused = await wait_topic(web, topic, lambda t: all(r.sync == "injected" for r in t.rounds[0].posts[0].replies))

    # The peers reject this mode when opening their first cross-review sessions.
    for name in unavailable:
        options.acp_agents[name] = agent(mode="plan")
        options.acp_agents[name].env["TEST_CONFIG_LOG"] = SecretStr(str(tmp_path / f"{name}.log"))
    async with serve(tmp_path, options) as web:
        assert (await web.post(endpoint, json={"id": uid(), "epoch": 1, "action": "resume"})).status_code == 202
        done = await wait_topic(web, topic, lambda t: t.info.state == "completed")
        posts = done.rounds[0].posts
        assert posts[0] == paused.rounds[0].posts[0]
        assert [r.agent for p in posts if p.stage == 1 for r in p.replies if r.status == "failed"] == list(unavailable)
        for name in unavailable:
            assert (tmp_path / f"{name}.log").read_text().splitlines().count("new") == 1
        remaining = [name for name in topic.info.members if name not in unavailable]
        assert [r.agent for p in posts if p.stage == 2 for r in p.replies] == remaining
        assert methods(tmp_path).count("thread/queue/add") == (3 if remaining else 2)
        assert sum("查看实时讨论" in t.question for t in done.dialogue) == 1
        assert "成员名只写 claude、agy 之一" in done.dialogue[-1].question


async def test_host_after_summary_keeps_thread_and_original_receipt(tmp_path: Path) -> None:
    async with serve(tmp_path, reviewers(tmp_path)) as web:
        topic = await discussion(web, "first")
        done = await wait_topic(web, topic, lambda t: t.info.state == "completed")
        cmd = {"id": uid(), "epoch": 1, "action": "start"}
        endpoint = f"topics/{topic.info.id}/host"
        for _ in range(2):
            assert (await web.post(endpoint, json=cmd)).status_code == 202
        end = await wait_topic(web, topic, lambda t: len(t.rounds) == 2 and t.info.state == "completed")
        assert end.dialogue[0] == done.dialogue[0] and end.info.thread == done.info.thread
        assert len(end.dialogue) == 4 and len(prompts(tmp_path, "agy")) == 3
        assert "本轮综合完成" in prompts(tmp_path, "agy")[-1]


async def test_over_budget_public_input_matches_stdin_and_reopened_record(tmp_path: Path) -> None:
    options = reviewers(tmp_path)
    async with serve(tmp_path, options) as web:
        topic = await discussion(web, "长记录核对")
        await wait_topic(web, topic, lambda t: t.info.state == "completed")
        for index in range(8):
            await publish(
                web,
                topic,
                "none",
                f"发言 {index} 开头" + "甲" * 7000 + f"发言 {index} 结尾",
                context=f"附件 {index} 开头" + "乙" * 7000 + f"附件 {index} 结尾",
            )
        await publish(web, topic, "agy", "只回答最后的邀请")
        await wait_topic(web, topic, lambda t: t.rounds[0].posts[-1].replies[0].sync == "injected")
    async with serve(tmp_path, options) as web:
        response = await web.get(f"topics/{topic.info.id}")
        assert response.status_code == 200
        reopened = Topic.model_validate_json(response.content)
    _, *notices, last = reopened.rounds[0].posts
    reading = last.reading
    assert reading and len(reading.omitted) == 2
    assert reading.omitted == ["q:" + post.request.id for post in notices[:2]]
    packet = prompts(tmp_path, "agy")[-1]
    assert len(prompts(tmp_path, "claude")) == 1 and len(prompts(tmp_path, "agy")) == 2
    assert 80_000 < len(packet) <= MAX_PROMPT_CHARS and packet.endswith("只回答最后的邀请")
    assert hashlib.sha256(packet.encode()).hexdigest() == reading.digest
    for index, post in enumerate(notices):
        assert post.notice == "injected" and not post.replies
        assert post.request.question.endswith(f"发言 {index} 结尾")
        assert post.request.context.endswith(f"附件 {index} 结尾")
        included = "q:" + post.request.id in reading.included
        for source in (post.request.question, post.request.context):
            assert (source in packet) == (source[:6] in packet) == included
    assert methods(tmp_path).count("thread/queue/add") == 1


def test_long_record_never_slices_an_answer_or_drops_current_question() -> None:
    intro = Note(id=uid(), epoch=1, to="all", question="最初的共同简报")
    first = Post(
        request=intro,
        created_at=1,
        replies=[
            Reply(agent="claude", status="completed", text="旧答开始" + "甲" * 70_000 + "完整结尾", updated_at=2),
            Reply(agent="agy", status="completed", text="很长的新答" + "乙" * 16_000 + "不可截短", updated_at=3),
        ],
    )
    newer = Post(
        request=Note(id=uid(), epoch=1, to="claude", question="明确的新范围", change=True),
        created_at=4,
        replies=[Reply(agent="claude", status="completed", text="最新结论" + "丙" * 28_000 + "末尾", updated_at=5)],
    )
    current = Post(request=Note(id=uid(), epoch=1, to="agy", question="问题全文"), created_at=6, replies=[])
    topic = Topic(
        info=TopicInfo(id=uid(), title="讨论", members=["claude", "agy"], origin=None, updated_at=6),
        rounds=[Round(posts=[first, newer, current], summary=Dispatch())],
    )
    text, reading = prepare(topic, current)
    assert len(text) <= MAX_PROMPT_CHARS and text.endswith("问题全文")
    assert reading.omitted == ["a:" + first.replies[0].id] and "旧答开始" not in text
    assert "明确的新范围" in text and "不可截短" in text and "末尾" in text
    assert "记录未附" in text
