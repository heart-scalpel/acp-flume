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


# Each model advertises its own effort choices. The first pair is the native default.
_HARNESSES = {
    "codex": {
        "gpt-6.3-astra": ["ultra", "high", "medium", "low"],
        "gpt-6.2-sol": ["high", "medium", "low"],
        "gpt-6-luna": ["medium", "low"],
    },
    "agy": {
        "gemini-4-neon": ["high", "xhigh", "medium", "low"],
        "gemini-4-carbon": ["low", "medium", "high"],
        "gemini-4-hydrogen": ["high", "low"],
    },
    "claude": {"auto/claude-opus-5-5[1m]": ["default", "high"], "sonnet": ["low"]},
}
_PROFILE = _HARNESSES.get(os.getenv("TEST_HARNESS", ""), {})


def trace(value: str) -> None:
    if path := os.getenv("TEST_CONFIG_LOG"):
        with Path(path).open("a") as stream:
            print(value, file=stream)


def selectors(mode: str, model: str, effort: str, effort_id: str) -> list[dict[str, object]]:
    items: list[dict[str, object]] = []
    if mode:
        items.append({"type": "select", "id": "mode", "name": "Mode", "currentValue": mode, "options": []})
    if effort_id:
        models = [{"value": key, "name": key.title()} for key in (_PROFILE or ("base", "plus", "reset", "ignored"))]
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
        levels = _PROFILE.get(model, ["low", "high"] if model == "plus" else ["low"])
        if (flag := os.getenv("TEST_LIMITED")) and Path(flag).exists():
            levels = [levels[0]]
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


def stream_progress(task: str) -> None:
    for i in range(6):
        if task == "progress-message":
            update("part")
        elif task == "progress-thought":
            update("private progress", kind="agent_thought_chunk")
        elif task == "progress-tool":
            call = {"sessionUpdate": "tool_call", "toolCallId": str(i), "title": "work"}
            send(method="session/update", params={"sessionId": "test", "update": call})
        elif task in ("progress-noise", "progress-output"):
            if task == "progress-noise":
                update("   ")
                update("another session", session="other")
                send(method="quota/status_update", params={"details": "private account"})
            text = "unchanged" if task == "progress-noise" else f"private progress {i}"
            status = {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "same",
                "status": "in_progress",
                "content": [{"type": "content", "content": {"type": "text", "text": text}}],
            }
            send(method="session/update", params={"sessionId": "test", "update": status})
        time.sleep(0.25)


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
    mode = ""
    model = next(iter(_PROFILE), "base")
    effort = _PROFILE.get(model, ["low"])[0]
    trace("new")
    config = selectors(mode, model, effort, effort_id)
    send(id=session["id"], result={"sessionId": "test", "configOptions": config})
    last = ""
    for line in sys.stdin:
        request = json.loads(line)
        if request["method"] == "session/set_config_option":
            params = request["params"]
            assert params["sessionId"] == "test"
            key, value = params["configId"], params["value"]
            trace(f"{key}={value}")
            if key == "mode":
                mode = "read-only"
            elif key == "model":
                if value != "ignored":
                    model, effort = value, _PROFILE.get(value, ["low"])[0]
                if value == "reset":
                    mode = "auto"
            else:
                assert key == effort_id
                effort = value
            send(id=request["id"], result={"configOptions": selectors(mode, model, effort, effort_id)})
            continue
        assert request["method"] == "session/prompt" and request["params"]["sessionId"] == "test"
        trace("prompt")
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
        if task == "update-config":
            effort = "low"
            changed = {
                "sessionUpdate": "config_option_update",
                "configOptions": selectors(mode, model, effort, effort_id),
            }
            send(method="session/update", params={"sessionId": "test", "update": changed})
        if task == "project-tool":
            assert not mode
            task = project_tool()
        send(method="auth/status_update", params={"state": "authenticated"})
        send(method="quota/status_update", params={"details": "private account"})
        if task in ("progress-message", "progress-thought", "progress-tool", "progress-noise", "progress-output"):
            stream_progress(task)
        if task == "live discussion":
            update("正在整理意见")
            time.sleep(2)
        if task == "sleep":
            update("working")
            time.sleep(60)
        if task == "exit":
            sys.exit(3)
        failures = {
            "rejected": (-32603, {"details": "private account"}),
            "auth-required": (-32000, {"details": "private account"}),
            "network-error": (-32603, {"code": "ENETUNREACH"}),
            "network-conflict": (-32000, {"code": "ECONNRESET"}),
            "permission-conflict": (-32000, {"status": 403}),
        }
        if task in failures:
            code, data = failures[task]
            send(id=request["id"], error={"code": code, "message": "sensitive diagnostic", "data": data})
            return
        call = {"toolCallId": "x"}
        if task == "permission-oversize":
            call["title"] = "private title" * 210
        if task == "permission-expired":
            call["title"] = "Run fixture-tool"
        options = [{"optionId": "yes", "name": "Allow", "kind": "allow_once"}]
        if task == "permanent":
            options.append({"optionId": "always", "name": "Always", "kind": "allow_always"})
        send(
            id=100,
            method="session/request_permission",
            params={
                "sessionId": "test",
                "toolCall": call,
                "options": options,
            },
        )
        assert json.loads(input())["result"]["outcome"] == {"outcome": "cancelled"}
        if task in ("permission-cancel", "permission-oversize", "permission-expired"):
            send(id=request["id"], result={"stopReason": "cancelled"})
            return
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
