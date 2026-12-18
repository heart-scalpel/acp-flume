"""Small independent JSON-RPC peer for exercising the ACP client over real stdio."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def send(**fields: object) -> None:
    print(json.dumps({"jsonrpc": "2.0", **fields}), flush=True)


def update(text: str, kind: str = "agent_message_chunk", session: str = "test") -> None:
    chunk = {"sessionUpdate": kind, "content": {"type": "text", "text": text}}
    send(method="session/update", params={"sessionId": session, "update": chunk})


def project_tool() -> str:
    call = {
        "toolCallId": "tool-1",
        "title": "Run fixture-tool",
        "kind": "execute",
        "locations": [{"path": str(Path.cwd() / "proof")}],
        "rawInput": {"command": "fixture-tool", "other": "sensitive diagnostic"},
    }
    send(method="session/update", params={"sessionId": "test", "update": {"sessionUpdate": "tool_call", **call}})
    options = [
        {"optionId": "permanent", "name": "Always", "kind": "allow_always"},
        {"optionId": "run-42", "name": "Allow once", "kind": "allow_once"},
        {"optionId": "no-19", "name": "Reject", "kind": "reject_once"},
    ]
    for session in ("other", "test"):
        params = {"sessionId": session, "toolCall": call, "options": options}
        send(id=91, method="session/request_permission", params=params)
        outcome = json.loads(input())["result"]["outcome"]
        if session == "other":
            assert outcome == {"outcome": "cancelled"}
        elif outcome == {"outcome": "selected", "optionId": "run-42"}:
            result = subprocess.check_output(["fixture-tool"], text=True).strip()
            with Path("proof").open("x") as proof:
                print(result, os.environ["VIRTUAL_ENV"], os.environ["CONDA_PREFIX"], sep="|", file=proof)
            return "ran"
        else:
            assert outcome == {"outcome": "selected", "optionId": "no-19"}
    return "declined"


def selectors(mode: str, model: str, effort: str, effort_id: str) -> list[dict[str, object]]:
    items: list[dict[str, object]] = []
    if mode:
        items.append({"type": "select", "id": "mode", "name": "Mode", "currentValue": mode, "options": []})
    if effort_id:
        models = [{"value": key, "name": key.title()} for key in ("base", "plus", "reset", "ignored")]
        items.append(
            {
                "type": "select",
                "id": "model",
                "name": "Model",
                "currentValue": model,
                "options": [{"group": "suite", "name": "Suite", "options": models}],
                "_meta": {"private": "sensitive diagnostic"},
            }
        )
        levels = ["low", "high"] if model == "plus" else ["low"]
        items.append(
            {
                "type": "select",
                "id": effort_id,
                "name": "Effort",
                "currentValue": effort,
                "options": [{"value": key, "name": key.title()} for key in levels],
                "category": "thought_level" if effort_id == "custom" else None,
            }
        )
    return items


def main() -> None:
    assert "FLUME_TEST_PRIVATE" not in os.environ
    assert sys.argv[1] == "literal argument"
    assert os.environ["EXPLICIT"] == "$literal"
    print("sensitive diagnostic" * 8000, file=sys.stderr)
    if marker := os.getenv("PID_FILE"):
        Path(marker).write_text(str(os.getpid()))
    init = json.loads(input())
    assert init["method"] == "initialize"
    send(id=init["id"], result={"protocolVersion": 1})
    session = json.loads(input())
    assert session["method"] == "session/new" and Path(session["params"]["cwd"]).samefile(Path.cwd())
    send(method="_auth/status_update", params={"authStatus": "private account"})
    effort_id = os.getenv("EFFORT_ID", "")
    mode, model, effort = "", "base", "low"
    config = selectors(mode, model, effort, effort_id)
    send(id=session["id"], result={"sessionId": "test", "configOptions": config})
    last = ""
    for line in sys.stdin:
        request = json.loads(line)
        if request["method"] == "session/set_config_option":
            params = request["params"]
            assert params["sessionId"] == "test"
            key, value = params["configId"], params["value"]
            if key == "mode":
                mode = "read-only"
            elif key == "model":
                if value != "ignored":
                    model, effort = value, "low"
                if value == "reset":
                    mode = "auto"
            else:
                assert key == effort_id
                effort = value
            send(id=request["id"], result={"configOptions": selectors(mode, model, effort, effort_id)})
            continue
        assert request["method"] == "session/prompt" and request["params"]["sessionId"] == "test"
        if marker and (mode or effort_id):
            Path(marker).write_text("prompt received")
        task = request["params"]["prompt"][0]["text"]
        if capture := os.getenv("TEST_PROMPTS"):
            with Path(capture).open("a") as stream:
                print(json.dumps(task, ensure_ascii=False), file=stream)
            task = f"{Path(capture).stem} 的独立意见（@agy 仅为引用）"
        elif task.startswith("ACP Flume 讨论成员："):
            # The ordinary echo fixture recognizes its test verbs in the body.
            task = task.split("\n\n", 1)[1]
        if task == "recall":
            task = last
        last = task
        if task == "settings":
            task = f"{mode}/{model}/{effort}"
        if task == "project-tool":
            assert not mode
            task = project_tool()
        send(method="auth/status_update", params={"state": "authenticated"})
        send(method="quota/status_update", params={"details": "private account"})
        if task == "live discussion":
            update("正在整理意见")
            time.sleep(2)
        if task == "sleep":
            update("working")
            time.sleep(60)
        if task == "exit":
            sys.exit(3)
        if task == "rejected":
            send(id=request["id"], error={"code": -32603, "message": "sensitive diagnostic"})
            return
        send(
            id=100,
            method="session/request_permission",
            params={
                "sessionId": "test",
                "toolCall": {"toolCallId": "x"},
                "options": [{"optionId": "yes", "name": "Allow", "kind": "allow_once"}],
            },
        )
        assert json.loads(input())["result"]["outcome"] == {"outcome": "cancelled"}
        update("private reasoning", kind="agent_thought_chunk")
        update("another session", session="other")
        if task == "malformed":
            send(method="session/update", params={"sessionId": "test", "update": {"content": "sensitive diagnostic"}})
        if task != "empty":
            update("x" * 128_001 if task == "large" else task)
            update("|" + os.getcwd())
        send(id=request["id"], result={"stopReason": "max_tokens" if task == "partial" else "end_turn"})


if __name__ == "__main__":
    main()
