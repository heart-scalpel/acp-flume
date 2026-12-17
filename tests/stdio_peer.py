"""Small independent JSON-RPC peer for exercising the ACP client over real stdio."""

import json
import os
import sys
import time
from pathlib import Path


def send(**fields: object) -> None:
    print(json.dumps({"jsonrpc": "2.0", **fields}), flush=True)


def update(text: str, kind: str = "agent_message_chunk", session: str = "test") -> None:
    chunk = {"sessionUpdate": kind, "content": {"type": "text", "text": text}}
    send(method="session/update", params={"sessionId": session, "update": chunk})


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
    send(id=session["id"], result={"sessionId": "test"})
    request = json.loads(input())
    if request["method"] == "session/set_config_option":
        assert request["params"]["sessionId"] == "test" and request["params"]["configId"] == "mode"
        mode = {"type": "select", "id": "mode", "name": "Mode", "currentValue": "read-only", "options": []}
        send(id=request["id"], result={"configOptions": [mode]})
        line = input()
        if marker:
            Path(marker).write_text("prompt received")
        request = json.loads(line)
    assert request["method"] == "session/prompt" and request["params"]["sessionId"] == "test"
    task = request["params"]["prompt"][0]["text"]
    send(method="auth/status_update", params={"state": "authenticated"})
    send(method="quota/status_update", params={"details": "private account"})
    if task == "sleep":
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
