#!/usr/bin/env python3
"""Offline Codex App Server peer. Test data lives exclusively in a temporary CODEX_HOME."""

import json
import os
import sys
import time
from pathlib import Path
from uuid import uuid4

# One citation matches the reviewer fixtures, the other must be flagged as missing.
SYNTHESIS = """本轮综合完成

结论要点
- 【已核实】断网时草稿先保存在本机（对照了共同简报）。——claude：「claude 的独立意见」
- 【有分歧】联网后是否自动重发还没定。——claude：「claude 的独立意见」；agy：「这句话不在任何原文里」"""

ORIGIN = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
CREATED = "33333333-3333-4333-8333-333333333333"
UNCERTAIN = "44444444-4444-4444-8444-444444444444"
TITLES = {
    ORIGIN: "发起会话",
    OTHER: "交互方案讨论",
    UNCERTAIN: "异常队列",
}


def send(**data: object) -> None:
    print(json.dumps(data), flush=True)


def main() -> None:
    assert sys.argv[1:] == ["app-server", "--stdio"]
    root = Path(os.environ["CODEX_HOME"])
    assert (root / "test-workspace").exists()
    for line in sys.stdin:
        request = json.loads(line)
        method = request["method"]
        params = request["params"]
        if method == "initialized":
            continue
        key = request["id"]
        result: dict[str, object] = {}
        tid = params.get("threadId")
        history = root / f"{tid}.jsonl"
        if method in {"thread/start", "thread/inject_items", "thread/queue/add"}:
            with (root / "topic-log.jsonl").open("a") as log:
                print(line.strip(), file=log)
        if method == "initialize":
            assert params["capabilities"]["experimentalApi"]
        elif method == "thread/list":
            assert params["currentAccountOnly"] and not params["archived"]
            ids = params.get("includedThreadIds", list(TITLES))
            result["data"] = [
                {"id": i, "name": label, "preview": "sensitive preview", "cwd": str(root)}
                for i, label in TITLES.items()
                if i in ids and (params.get("searchTerm") or "") in label
            ]
        elif method == "thread/read":
            assert history.is_file() and not params["includeTurns"]
            result["thread"] = {"id": tid, "cwd": str((root / "native-project").resolve())}
        elif method == "thread/start":
            if (root / "native-project").is_dir() and params["cwd"] == str((root / "native-project").resolve()):
                assert params == {"cwd": str((root / "native-project").resolve()), "ephemeral": False}
            else:
                assert params["sandbox"] == "read-only" and not params["ephemeral"]
            tid = CREATED if not (root / f"{CREATED}.jsonl").exists() else str(uuid4())
            (root / f"{tid}.jsonl").touch()
            if (root / "drop-create").exists():
                sys.exit(3)
            result["thread"] = {"id": tid, "cwd": str(root)}
        elif method == "thread/name/set":
            assert history.is_file()
            if params["name"] == "讨论 · 桌面保持打开":
                (root / f"{tid}.open").touch()
        elif method == "thread/resume":
            assert history.is_file()
            if (root / f"{tid}.open").exists():
                send(id=key, error={"code": -32600, "message": f"thread {tid} already has an active writer"})
                continue
            result["thread"] = {"id": tid, "cwd": str(root)}
        elif method == "thread/inject_items":
            assert history.is_file() and params["items"][0]["role"] == "assistant"
            if (root / "reject-inject").exists():
                send(id=key, error={"code": -32600})
                continue
        elif method == "thread/queue/list":
            result["data"] = []
        elif method == "thread/turns/list":
            result["data"] = [json.loads(s) for s in reversed(history.read_text().splitlines())]
        elif method in ("thread/queue/add", "turn/start"):
            with (root / "received.jsonl").open("a") as stream:
                print(line.strip(), file=stream)
            if method == "thread/queue/add":
                if params["threadId"] == UNCERTAIN:
                    sys.exit(3)
                assert tid in TITLES or history.is_file()
                result["queuedSubmission"] = {"id": "q", "clientUserMessageId": params["clientUserMessageId"]}
                if history.is_file():
                    completed = time.time_ns() // 1_000_000
                    stamp = completed // 1000
                    text = params["input"][0]["text"]
                    if "native-approval-case" in text:
                        item = {"type": "userMessage", "clientId": params["clientUserMessageId"]}
                        identity = {"threadId": tid, "turnId": "native-turn"}
                        send(method="item/started", params={**identity, "item": item})
                        for turn_id, expected in (("foreign-turn", "decline"), ("native-turn", "accept")):
                            command = {"command": "fixture-tool", "availableDecisions": ["accept", "decline"]}
                            send(
                                id="confirm",
                                method="item/commandExecution/requestApproval",
                                params={**identity, "turnId": turn_id, "itemId": "exec", **command},
                            )
                            assert json.loads(input())["result"]["decision"] == expected
                    if (root / "edit-queue").exists():
                        params["input"][0]["text"] = "edited in desktop"
                    answer = SYNTHESIS if "查看实时讨论" in text else f"回复 {text}"
                    turn = {
                        "id": str(uuid4()),
                        "status": "completed",
                        "startedAt": stamp,
                        "completedAt": stamp,
                        "items": [
                            {
                                "type": "userMessage",
                                "startedAtMs": (stamp + 15) * 1000,
                                "content": params["input"],
                                "clientId": params["clientUserMessageId"],
                            },
                            {"type": "agentMessage", "phase": "commentary", "text": "private progress"},
                            {
                                "type": "agentMessage",
                                "phase": "final_answer",
                                "text": answer,
                                "completedAtMs": completed,
                            },
                        ],
                    }
                    with history.open("a") as turns:
                        print(json.dumps(turn), file=turns)
                    if (root / "drop-queue").exists():
                        sys.exit(3)
            else:
                assert history.is_file()
                result["turn"] = {"id": "turn", "status": "inProgress"}
        else:
            raise ValueError(f"Unexpected method {method}")
        send(id=key, result=result)
        if method == "turn/start":
            send(method="turn/completed", params={"threadId": tid, "turn": {"id": "turn", "status": "completed"}})
    if (root / "delay-exit").exists():
        time.sleep(0.3)
        (root / "closed").touch()


if __name__ == "__main__":
    main()
