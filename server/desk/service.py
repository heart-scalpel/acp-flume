"""Own in-flight jobs independently of browser tabs, with one durable receipt per transfer."""

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Literal

from server.config import Options

from .codex import Codex
from .conversations import Conversations
from .discussion import Discussions
from .models import Agent, Ask, Delivery, Exchange, Problem, Return, Session, Thread, Workspace
from .store import Store

logger = logging.getLogger(__name__)


class Desk:
    def __init__(self, options: Options, concurrency: dict[str, int], store: Store, codex: Codex) -> None:
        self.store = store
        self.codex = codex
        self.pool = Conversations(options, concurrency, store)
        self.agents = [
            Agent(name=name, mode=spec.session_mode, model=spec.model)
            for name, spec in options.acp_agents.items()
            if options.limits.max_tool_calls
        ]
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.transfers: set[asyncio.Task[None]] = set()
        self.partial: dict[str, list[str]] = {}
        self.changed = asyncio.Event()
        self.revision = 0
        self.discussions = Discussions(self)

    def notify(self, *, preview: bool = False) -> None:
        if not preview:
            self.revision += 1
        self.changed.set()
        self.changed = asyncio.Event()

    def save(self, turn: Exchange) -> Exchange:
        self.store.save(turn)
        self.notify()
        return turn

    def workspace(self, thread: str | None) -> Workspace:
        return Workspace(agents=self.agents, sessions=self.store.summaries(thread), topics=self.store.topics(thread))

    def _preview(self, turn: Exchange) -> Exchange:
        if turn.status == "running" and (chunks := self.partial.get(turn.request.id)):
            return turn.model_copy(update={"answer": "".join(chunks)})
        return turn

    def session(self, session_id: str) -> Session:
        result = self.store.session(session_id)
        result.turns[-1] = self._preview(result.turns[-1])
        return result

    async def events(self) -> AsyncIterator[str]:
        # Only durable changes invalidate history. Streaming never broadcasts answer text to other tabs.
        revision = -1
        sizes: dict[str, int] = {}
        while True:
            changed = self.changed
            if revision != self.revision:
                revision = self.revision
                yield "data: update\n\n"
            current = {key: len(chunks) for key, chunks in self.partial.items()}
            for key, size in current.items():
                if size > sizes.get(key, 0):
                    yield f"event: preview\ndata: {key}\n\n"
            sizes = current
            try:
                async with asyncio.timeout(20):
                    await changed.wait()
            except TimeoutError:
                yield ": keepalive\n\n"
            await asyncio.sleep(0.15)

    async def close(self) -> None:
        await self.discussions.close()
        pending = [*self.tasks.values(), *self.transfers]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await self.pool.close()
        self.store.close()

    def ask(self, ask: Ask) -> Exchange:
        if existing := self.store.find(ask.id):
            if existing.request != ask:
                raise Problem(409, "duplicate", "请求编号已被使用，请检查原始请求。")
            return existing
        if not any(a.name == ask.agent for a in self.agents):
            raise Problem(422, "unknown_agent", "助手未启用，请检查 config.yaml。")
        if len(self.tasks) + len(self.discussions.reviewers) >= 24:
            raise Problem(429, "capacity", "当前请求较多，请稍后再试。")
        turn = self.store.start(ask)
        task = asyncio.create_task(self._run(turn))
        self.tasks[ask.id] = task
        task.add_done_callback(lambda _: self.tasks.pop(ask.id, None))
        self.notify()
        return turn

    async def _run(self, turn: Exchange) -> None:
        key = turn.request.id
        chunks = self.partial[key] = []

        def preview(text: str) -> None:
            chunks.append(text)
            self.notify(preview=True)

        try:
            answer = await self.pool.run(turn, preview)
        except asyncio.CancelledError:
            self.save(turn.model_copy(update={"status": "cancelled"}))
            raise
        except Exception as exc:
            logger.warning("ACP turn=%s agent=%s failed=%s", key, turn.request.agent, type(exc).__name__)
            detail = (
                "等待助手超时，请稍后重试。"
                if isinstance(exc, TimeoutError)
                else "未收到完整回复，请检查助手登录和配置。"
            )
            self.save(turn.model_copy(update={"status": "failed", "error": detail}))
        else:
            completed = turn.model_copy(update={"status": "completed", "answer": answer})
            if turn.destination in ("web", "inline"):
                self.save(completed)
            else:
                self._send(completed, Return(id=key, target=turn.destination))
        finally:
            self.partial.pop(key, None)

    async def cancel(self, key: str) -> Exchange:
        turn = self.store.get(key)
        if turn.status == "running" and (task := self.tasks.get(key)):
            task.cancel()
            await asyncio.wait({task})
            if self.store.get(key).status == "running":
                return self.save(turn.model_copy(update={"status": "cancelled"}))
        return self.store.get(key)

    async def result(self, key: str, wait: bool) -> Exchange:
        deadline = asyncio.get_running_loop().time() + 15
        while True:
            turn = self.store.get(key)
            if not wait:
                return self._preview(turn)
            if turn.status != "running" and not any(d.status == "sending" for d in turn.deliveries):
                return turn
            try:
                async with asyncio.timeout_at(deadline):
                    await self.changed.wait()
            except TimeoutError:
                return self.store.get(key)

    def receive(self, key: str) -> Exchange:
        turn = self.store.get(key)
        if turn.status != "completed" or turn.destination != "inline":
            raise Problem(409, "not_inline", "没有可由发起聊天接收的结果。")
        return self.save(turn.model_copy(update={"received": True})) if not turn.received else turn

    def transfer(self, key: str, request: Return) -> Exchange:
        turn = self.store.get(key)
        if turn.status != "completed":
            raise Problem(409, "incomplete", "只能回传完整回复。")
        for item in turn.deliveries:
            if item.id == request.id:
                if item.target != request.target:
                    raise Problem(409, "duplicate", "回传编号已用于另一个目标。")
                return turn
            if item.status == "sending":
                raise Problem(409, "sending", "正在回传，请等待确认。")
            same_target = item.target == request.target or (item.thread and item.thread.id == request.target)
            if same_target and item.status in ("queued", "sent", "unknown"):
                raise Problem(409, "already_sent", "已尝试回传至该聊天，请先核对队列。")
        return self._send(turn, request)

    def _send(self, turn: Exchange, request: Return) -> Exchange:
        delivery = Delivery(id=request.id, target=request.target, status="sending")
        sending = self.save(turn.model_copy(update={"deliveries": [*turn.deliveries, delivery]}))
        task = asyncio.create_task(self._deliver(sending, delivery))
        self.transfers.add(task)
        task.add_done_callback(self.transfers.discard)
        return sending

    async def _deliver(self, turn: Exchange, delivery: Delivery) -> None:
        def update(item: Delivery) -> None:
            current = self.store.get(turn.request.id)
            items = [item if d.id == item.id else d for d in current.deliveries]
            self.save(current.model_copy(update={"deliveries": items}))

        def record(thread: Thread, status: Literal["sending", "queued", "sent"]) -> None:
            nonlocal delivery
            delivery = delivery.model_copy(update={"status": status, "thread": thread})
            update(delivery)

        try:
            origin = turn.request.source_thread or self.store.info(turn.session_id).origin
            await self.codex.deliver(turn, delivery, record, origin=origin)
        except (Exception, asyncio.CancelledError) as exc:
            logger.warning("Codex delivery=%s failure=%s", delivery.id, type(exc).__name__)
            if delivery.status == "sending":
                uncertain = delivery.thread and not (isinstance(exc, Problem) and exc.failure.code == "codex_rejected")
                status = "unknown" if uncertain else "failed"
                reason = exc.failure.message if isinstance(exc, Problem) else "未确认回传，请核对目标聊天。"
                update(delivery.model_copy(update={"status": status, "error": reason}))
            elif delivery.status == "sent":
                update(delivery.model_copy(update={"error": "未确认 Codex 首轮完成，请打开聊天查看。"}))
            if isinstance(exc, asyncio.CancelledError):
                raise
