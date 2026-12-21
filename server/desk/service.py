"""Own in-flight jobs independently of browser tabs, with one durable receipt per transfer."""

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Callable
from typing import Literal

from server.config import Options

from .codex import Codex
from .conversations import Conversations, prompt
from .discussion import Discussions
from .failures import acp_problem, interruption
from .models import (
    Agent,
    Ask,
    Delivery,
    Exchange,
    HarnessCatalog,
    ModelState,
    Problem,
    Return,
    Session,
    SetArchive,
    SetLevel,
    Thread,
    Workspace,
)
from .ports import Desktop, ModelReporter, Reviewers
from .store import Store

logger = logging.getLogger(__name__)


class Desk:
    @classmethod
    def local(cls, options: Options, concurrency: dict[str, int], store: Store, codex: Codex) -> "Desk":
        agents = [
            Agent.from_spec(name, spec) for name, spec in options.acp_agents.items() if options.limits.max_tool_calls
        ]
        return cls(store, agents, Conversations(options, concurrency, codex.projects), codex)

    def __init__(self, store: Store, agents: list[Agent], pool: Reviewers, codex: Desktop) -> None:
        self.store = store
        self.codex = codex
        self.pool = pool
        self.agents = agents
        self.catalogs: dict[str, tuple[float, HarnessCatalog]] = {}
        self.probes = {agent.name: asyncio.Lock() for agent in agents}
        self.probe_slots = asyncio.Semaphore(3)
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

    def workspace(self, thread: str | None, *, archived: bool = False) -> Workspace:
        # Codex thread lookups must retain every association, including hidden chats.
        return Workspace(
            agents=[a.model_copy(update={"preset": self.store.preset(a.name)}) for a in self.agents],
            sessions=self.store.summaries(thread, archived=archived),
            topics=self.store.topics(thread, archived=archived),
        )

    def set_archive(self, request: SetArchive) -> Workspace:
        self.store.set_archive(request)
        self.notify()
        return self.workspace(None)

    def agent(self, name: str) -> Agent:
        for agent in self.agents:
            if agent.name == name:
                return agent
        raise Problem(422, "unknown_agent", "助手未启用，请检查 config.yaml。")

    async def catalog(self, name: str, *, refresh: bool = False) -> HarnessCatalog:
        self.agent(name)
        async with self.probes[name]:
            cached = self.catalogs.get(name)
            if cached and time.monotonic() - cached[0] < (5 if refresh else 300):
                return cached[1]
            async with self.probe_slots:
                catalog = await self.pool.inspect(name)
            if cached and cached[1].choices == catalog.choices and cached[1].native == catalog.native:
                catalog = cached[1]
            self.catalogs[name] = time.monotonic(), catalog
            return catalog

    def set_level(self, name: str, request: SetLevel) -> Agent:
        agent = self.agent(name)
        preset = None
        if request.level is not None:
            cached = self.catalogs.get(name)
            if not cached or cached[1].id != request.catalog_id or time.monotonic() - cached[0] >= 300:
                raise Problem(409, "catalog_expired", "助手选项已更新，请核对后重新选择。")
            catalog = cached[1]
            preset = next((p for p in catalog.choices if p.level == request.level), None)
            if not preset or catalog.locked:
                raise Problem(422, "level_unavailable", catalog.locked or "助手不支持该档位。")
        current = self.store.preset(name)
        if current != preset:
            if (current.level if current else None) != request.previous:
                raise Problem(409, "level_changed", "另一窗口已更改默认强度，请核对后重新选择。")
            self.store.set_preset(name, preset)
            self.notify()
        return agent.model_copy(update={"preset": preset})

    def _preview(self, turn: Exchange) -> Exchange:
        if turn.status == "running" and (chunks := self.partial.get(turn.request.id)):
            return turn.model_copy(update={"answer": "".join(chunks)})
        return turn

    def session(self, session_id: str) -> Session:
        result = self.store.session(session_id)
        result.turns[-1] = self._preview(result.turns[-1])
        return result

    async def events(self, linked: Callable[[], bool] | None = None) -> AsyncGenerator[str]:
        # Only durable changes invalidate history. Streaming never broadcasts answer text to other tabs.
        online: bool | None = None
        revision = -1
        sizes: dict[str, int] = {}
        while True:
            changed = self.changed
            if linked and (connected := linked()) != online:
                online = connected
                yield f"event: bridge\ndata: {'online' if online else 'offline'}\n\n"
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
        self.agent(ask.agent)
        if len(self.tasks) + len(self.discussions.reviewers) >= 24:
            raise Problem(429, "capacity", "当前请求较多，请稍后再试。")
        turn = self.store.start(ask)
        task = asyncio.create_task(self._run(turn))
        self.tasks[ask.id] = task
        task.add_done_callback(lambda _: self.tasks.pop(ask.id, None))
        self.notify()
        return turn

    async def review(
        self, turn: Exchange, preview: Callable[[str], None], history: list[Exchange], report: ModelReporter
    ) -> str:
        return await self.pool.run(
            turn.request.agent,
            turn.session_id,
            prompt(turn, []),
            prompt(turn, history),
            preview,
            task=turn.request.project_task(),
            preset=turn.preset,
            report=report,
        )

    async def _run(self, turn: Exchange) -> None:
        key = turn.request.id
        chunks = self.partial[key] = []

        def preview(text: str) -> None:
            chunks.append(text)
            self.notify(preview=True)

        def report(actual: ModelState) -> None:
            nonlocal turn
            turn = self.save(turn.model_copy(update={"actual": actual}))

        try:
            answer = await self.review(turn, preview, self.store.recent(turn.session_id), report)
        except asyncio.CancelledError:
            self.save(turn.model_copy(update={"status": "cancelled"}))
            raise
        except Exception as exc:
            problem = acp_problem(exc)
            logger.warning("ACP turn=%s agent=%s failure=%s", key, turn.request.agent, problem.failure.code)
            detail = interruption(turn.request, problem)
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
        # Let the skill check host-only permission requests while the native turn is live.
        deadline = asyncio.get_running_loop().time() + (1 if self.store.get(key).request.project else 15)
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
                rejected = isinstance(exc, Problem) and exc.failure.code == "codex_rejected"
                lost = isinstance(exc, Problem) and exc.failure.code == "bridge_lost"
                # During shutdown the host can already have queued the message
                # while both progress events are still in transit.
                uncertain = (
                    isinstance(exc, asyncio.CancelledError) or lost or (delivery.thread is not None and not rejected)
                )
                status = "unknown" if uncertain else "failed"
                reason = exc.failure.message if isinstance(exc, Problem) else "未确认回传，请核对目标聊天。"
                update(delivery.model_copy(update={"status": status, "error": reason}))
            elif delivery.status == "sent":
                update(delivery.model_copy(update={"error": "未确认 Codex 首轮完成，请打开聊天查看。"}))
            if isinstance(exc, asyncio.CancelledError):
                raise
