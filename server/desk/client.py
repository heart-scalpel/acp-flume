"""Codex skill entry point. A foreground answer goes back through the invoking tool exactly once."""

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx
from pydantic import TypeAdapter, ValidationError

from .models import (
    DEFAULT_PORT,
    READY,
    Ask,
    Exchange,
    Failure,
    HostCommand,
    Id,
    Note,
    OpenTopic,
    Return,
    Session,
    Target,
    Threads,
    Topic,
    Workspace,
    session_url,
    topic_url,
)
from .projects import Decide, Inspect, Register, Toolchain, control

ROOT = Path(__file__).resolve().parents[2]
STACK_PORT = ROOT / ".local/stack/desk.port"


def local_client(port: int) -> httpx.Client:
    return httpx.Client(
        base_url=f"http://127.0.0.1:{port}/api/",
        headers={"X-Flume-Client": "1"},
        trust_env=False,
        timeout=25,
    )


def ready(client: httpx.Client) -> bool:
    try:
        response = client.get("ready", timeout=2)
    except httpx.ConnectError:
        return False
    if response.status_code == 503 and response.headers.get("content-type", "").startswith("application/json"):
        detail = response.json()
        if isinstance(detail, dict) and detail.get("code") == "bridge_offline":
            raise RuntimeError("本机连接程序未就绪，请运行 make docker-up。")
    if response.status_code != 200 or response.json() != READY:
        raise RuntimeError("端口正在被其他服务使用。")
    return True


def _connect(client: httpx.Client, port: int) -> None:
    mode = os.getenv("FLUME_DESK_MODE", "auto")
    if mode not in ("auto", "compose"):
        raise RuntimeError("FLUME_DESK_MODE 只支持 auto 或 compose。")
    selected = STACK_PORT.is_file() and STACK_PORT.read_text().strip() == str(port)
    if mode == "compose" and not selected:
        raise RuntimeError("技能仅连接已选的 Compose 工作台，请运行 make docker-up，调用技能时省略 --port。")
    if ready(client):
        return
    if selected:
        raise RuntimeError("Compose 工作台未就绪，请运行 make docker-up。")
    if not (ROOT / "web/dist/index.html").is_file():
        raise RuntimeError(f"请先在 {ROOT} 运行 make web-build。")
    log = ROOT / ".local/desk/server.log"
    log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Several new chats may invoke the skill simultaneously on a cold start.
    with log.with_name("start.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not ready(client):
            _start(client, port, log)


def _start(client: httpx.Client, port: int, log: Path) -> None:
    with log.open("ab") as output:
        process = subprocess.Popen(
            [sys.executable, "-m", "server.desk", "--port", str(port)],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            start_new_session=True,
            env={k: v for k, v in os.environ.items() if k not in {"CODEX_THREAD_ID", "CODEX_SESSION_ID"}},
        )
    for _ in range(150):
        if ready(client):
            return
        if process.poll() is not None:
            break
        time.sleep(0.1)
    raise RuntimeError(f"Flume 未就绪，请检查 {log}。")


def _body(response: httpx.Response) -> bytes:
    if response.is_error:
        raise RuntimeError(Failure.model_validate_json(response.content).message)
    return response.content


def _project(args: argparse.Namespace, thread: str, agents: list[str]) -> str | None:
    if args.isolated or not agents:
        return None
    registration = Register(
        request=args.request_id,
        thread=thread,
        agents=agents,
        new_thread=args.action == "discuss" or (args.action == "ask" and args.target == "new"),
        directory=os.environ.get("FLUME_CALLER_CWD", os.getcwd()),
        toolchain=Toolchain(
            path=os.getenv("FLUME_CALLER_PATH"),
            virtual_env=os.getenv("FLUME_CALLER_VIRTUAL_ENV") or None,
            conda_prefix=os.getenv("FLUME_CALLER_CONDA_PREFIX") or None,
        ),
    )
    registered = control(args.port, registration)
    if not registered.project:
        raise RuntimeError("本机项目未确认，任务未提交。")
    return registered.project


def _visible(session: Session, thread: str) -> list[Exchange]:
    # Receiving one handoff doesn't opt the destination chat into every other exchange.
    if session.info.origin == thread:
        return session.turns
    return [
        turn
        for turn in session.turns
        if turn.request.source_thread == thread
        or any(d.thread and d.thread.id == thread and d.status in ("sent", "queued") for d in turn.deliveries)
    ]


def _input() -> tuple[str, str]:
    text = sys.stdin.read(16_002)
    if len(text) > 16_001:
        raise RuntimeError("输入过长，请缩短问题和上下文。")
    question, _, context = text.strip().partition("\n")
    return question.strip(), context.strip()


def _discussion(args: argparse.Namespace, client: httpx.Client, thread: str) -> None:
    if args.action == "discuss":
        question, context = _input()
        data = OpenTopic(
            id=args.request_id,
            source_thread=thread,
            members=args.members,
            project=_project(args, thread, args.members),
            title=args.title,
            hosted=args.host,
            question=question,
            context=context,
        )
        topic = Topic.model_validate_json(_body(client.post("topics", json=data.model_dump())))
        deadline = time.monotonic() + 10
        while not topic.info.error and topic.info.binding in ("pending", "creating") and time.monotonic() < deadline:
            time.sleep(0.25)
            topic = Topic.model_validate_json(_body(client.get(f"topics/{topic.info.id}")))
    else:
        choices = Workspace.model_validate_json(_body(client.get("workspace", params={"thread": thread}))).topics
        selected = [i for i in choices if (i.id == args.topic if args.topic else i.thread and i.thread.id == thread)]
        if len(selected) != 1:
            raise RuntimeError("当前聊天未绑定该讨论。请用 sessions 查看关联的讨论编号。")
        path = f"topics/{selected[0].id}"
        topic = Topic.model_validate_json(_body(client.get(path)))
        if args.action == "post":
            question, context = _input()
            members = topic.info.members if args.to in ("all", "reviewers") else [args.to]
            note = Note(
                id=args.request_id,
                project=_project(args, thread, members if args.to != "none" else []),
                to=args.to,
                source_thread=thread,
                epoch=len(topic.rounds),
                question=question,
                context=context,
                change=args.change,
                hosted=args.host,
            )
            topic = Topic.model_validate_json(_body(client.post(f"{path}/posts", json=note.model_dump())))
        elif args.action == "host":
            command = HostCommand(
                id=args.request_id, epoch=len(topic.rounds), action=args.operation, source_thread=thread
            )
            topic = Topic.model_validate_json(_body(client.post(f"{path}/host", json=command.model_dump())))
    info = topic.info
    current = topic.rounds[-1]
    result: dict[str, object] = {
        "url": topic_url(args.port, info.id),
        "topic_id": info.id,
        "round": len(topic.rounds),
        "chat": f"codex://threads/{info.thread.id}" if info.binding == "ready" and info.thread else None,
        "binding": info.binding,
        "summary": current.summary.status,
        "hosting": (
            {
                "paused": current.host.paused,
                "invited": sum(1 for p in current.posts if p.stage and p.replies),
                "limit": 2,
            }
            if current.host
            else None
        ),
        "waiting": topic.waiting,
        "error": info.error,
    }
    if args.action == "topic":
        result["posts"] = [p.model_dump(exclude={"request": {"context"}}) for p in current.posts]
        result["synthesis"] = next((t.answer for t in topic.dialogue if t.client_id == current.summary.id), None)
        if args.history:
            from .public_record import entries

            result["history"] = [
                {"reference": e.key, "time": e.when, "author": e.author, "kind": e.kind, "text": e.text}
                for e in entries(topic)
            ]
    else:
        result["request_id"] = args.request_id
    print(json.dumps(result, ensure_ascii=False))


def _run(args: argparse.Namespace, client: httpx.Client, thread: str) -> None:
    if args.action == "pending":
        print(control(args.port, Inspect(thread=thread, request=args.request)).model_dump_json(exclude_none=True))
        return
    if args.action in ("approve", "reject"):
        decision = Decide(thread=thread, permission=args.permission, allow=args.action == "approve")
        control(args.port, decision)
        print(json.dumps({"permission": decision.permission, "allowed_once": decision.allow}))
        return
    if args.action in ("discuss", "topic", "post", "host"):
        _discussion(args, client, thread)
        return
    if args.action == "threads":
        matches = Threads.model_validate_json(_body(client.get("threads", params={"q": args.search})))
        print(matches.model_dump_json())
        return
    if args.action in ("wait", "cancel"):
        key = TypeAdapter(Id).validate_python(args.turn, strict=True)
        response = client.get(f"turns/{key}")
        waiting = Exchange.model_validate_json(_body(response))
        if waiting.request.source_thread != thread:
            raise RuntimeError("这项任务不属于当前发起聊天。")
        if args.action == "cancel":
            cancelled = Exchange.model_validate_json(_body(client.post(f"turns/{key}/cancel")))
            print(json.dumps({"turn_id": key, "status": cancelled.status}))
            return
    elif args.action in ("sessions", "read", "deliver"):
        workspace = Workspace.model_validate_json(_body(client.get("workspace", params={"thread": thread})))
        if args.action == "sessions":
            print(workspace.model_dump_json())
            return
        if not any(s.id == args.session for s in workspace.sessions):
            raise RuntimeError("当前聊天未关联此会话。")
        session = Session.model_validate_json(_body(client.get(f"sessions/{args.session}")))
        visible = _visible(session, thread)
        if args.action == "read":
            window = session.model_copy(update={"turns": visible[-args.limit :]})
            print(window.model_dump_json(exclude={"turns": {"__all__": {"request": {"context"}}}}))
            return
        if not any(t.request.id == args.turn for t in visible):
            raise RuntimeError("该轮次不属于当前会话。")
        transfer = Return(id=args.request_id, target=args.target)
        response = client.post(f"turns/{args.turn}/deliver", json=transfer.model_dump())
    else:
        question, context = _input()
        target = TypeAdapter(Target).validate_python(args.target, strict=True) if args.target else None
        ask = Ask(
            id=args.request_id,
            source_thread=thread,
            agent=args.agent,
            project=_project(args, thread, [args.agent]),
            question=question,
            context=context,
            session_id=args.session,
            title=args.title,
            target=target or (thread if args.background else "inline"),
        )
        response = client.post("turns", json=ask.model_dump())
    turn = Exchange.model_validate_json(_body(response))
    base = session_url(args.port, turn.session_id)
    info: dict[str, object] = {"url": base, "session_id": turn.session_id, "turn_id": turn.request.id}
    if args.action != "wait" and args.background:
        print(json.dumps(info))
        return
    print(json.dumps(info), file=sys.stderr, flush=True)
    project = turn.request.project and args.action in ("ask", "wait")
    while turn.status == "running" or any(d.status == "sending" for d in turn.deliveries):
        if project:
            state = control(args.port, Inspect(thread=thread, request=turn.request.id))
            if state.pending:
                print(json.dumps({**info, "status": "awaiting_permission", **state.model_dump(exclude_none=True)}))
                return
        turn = Exchange.model_validate_json(_body(client.get(f"turns/{turn.request.id}?wait=true")))
    if project:
        state = control(args.port, Inspect(thread=thread, request=turn.request.id))
        info.update(state.model_dump(exclude_none=True, exclude={"pending"}))
    if turn.status != "completed":
        raise RuntimeError(turn.error or "本轮已取消。")
    print(
        json.dumps(
            {
                **info,
                "agent": turn.request.agent,
                "actual": turn.actual.model_dump() if turn.actual else None,
                "answer": turn.answer,
                "deliveries": [d.model_dump() for d in turn.deliveries],
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    if turn.destination == "inline" and args.action in ("ask", "wait"):
        _body(client.post(f"turns/{turn.request.id}/receive"))
    if turn.deliveries and turn.deliveries[-1].status in ("failed", "unknown"):
        raise RuntimeError("回答已保存，回传未确认。请先核对目标聊天。")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port", type=int, default=STACK_PORT.read_text().strip() if STACK_PORT.exists() else DEFAULT_PORT
    )
    actions = parser.add_subparsers(dest="action", required=True)
    ask = actions.add_parser("ask", help="stdin: first line is the question, following lines are selected context")
    ask.add_argument("agent")
    ask.add_argument("--session")
    ask.add_argument("--title")
    ask.add_argument("--target", help="new or a specific Codex thread UUID")
    actions.add_parser("sessions")
    actions.add_parser("pending", help="Show project approvals for this Codex chat").add_argument("request", nargs="?")
    for action in ("approve", "reject"):
        actions.add_parser(action, help="Resolve one pending permission").add_argument("permission")
    for action in ("wait", "cancel"):
        actions.add_parser(action, help="Follow or stop an existing task, without reissuing it").add_argument("turn")
    discuss = actions.add_parser("discuss", help="Open one live discussion and a new Codex thread")
    discuss.add_argument("members", nargs="+")
    discuss.add_argument("--title")
    inspect = actions.add_parser("topic", help="Read the current round of a linked discussion")
    inspect.add_argument("--history", action="store_true", help="Include the complete public transcript")
    post = actions.add_parser("post", help="Publish to the room. Only named recipients answer.")
    post.add_argument("--to", default="none", help="none, codex, a member, reviewers, or all (new round)")
    post.add_argument("--change", action="store_true", help="Mark a change to the shared requirements")
    host = actions.add_parser("host", help="Delegate two peer reviews, pause or resume the existing delegation")
    host.add_argument("operation", choices=["start", "pause", "resume"])
    for cmd in (ask, discuss, post):
        cmd.add_argument(
            "--isolated", action="store_true", help="Use the disposable ACP workspace and its configured mode"
        )
    for cmd in (inspect, post, host):
        cmd.add_argument("topic", nargs="?")
    for cmd in (discuss, post):
        cmd.add_argument("--host", action="store_true", help="Ask Codex to host two peer reviews in a new round")
    for cmd in (discuss, post, host):
        cmd.add_argument("--request-id", default=str(uuid4()))
    read = actions.add_parser("read", help="Latest associated exchanges, without the raw context field")
    read.add_argument("session")
    read.add_argument("--limit", type=int, default=1, choices=range(1, 9))
    actions.add_parser("threads").add_argument("--search", default="")
    send = actions.add_parser("deliver")
    send.add_argument("session")
    send.add_argument("turn")
    send.add_argument("target")
    for command in (ask, send):
        command.add_argument("--request-id", default=str(uuid4()))
        command.add_argument("--background", action="store_true")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Invalid loopback port")
    try:
        thread = TypeAdapter(Id).validate_python(os.getenv("CODEX_THREAD_ID"), strict=True)
        with local_client(args.port) as client:
            _connect(client, args.port)
            _run(args, client, thread)
    except ValidationError:
        parser.error("请检查 CODEX_THREAD_ID、会话编号、目标和输入长度。")
    except (httpx.HTTPError, OSError, ValueError) as exc:
        parser.error(f"本机 Flume 通信异常 ({type(exc).__name__})，请核对会话后再试。")
    except RuntimeError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
