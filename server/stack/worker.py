"""Execute the fixed desktop operations. The private connection never accepts command lines or paths."""

import asyncio
import logging
from collections.abc import Callable
from contextlib import AsyncExitStack
from functools import partial
from pathlib import Path

from server.config import Options
from server.delegation import DirectAgent
from server.desk.codex import Codex, Rpc
from server.desk.conversations import Conversations
from server.desk.failures import acp_problem
from server.desk.models import ModelState, Problem, Thread
from server.desk.ports import Progress

from . import protocol as wire
from .config import PublicConfig

logger = logging.getLogger(__name__)


class Worker:
    def __init__(self, opts: Options, spec: PublicConfig, codex: Codex, bindings: Path, service: wire.Service) -> None:
        self.hello = spec.hello(service)
        self.service = service
        self.codex = codex
        self.bindings = bindings
        self.enabled = {r.agent.name: r.concurrency for r in spec.routes}
        self.pool = Conversations(opts, self.enabled, codex.projects)
        self.direct = (
            {r.agent.name: DirectAgent(opts, r.agent.name) for r in spec.routes} if service == "gateway" else {}
        )
        self.channels: dict[str, tuple[Rpc, AsyncExitStack]] = {}
        self.locks: dict[str, asyncio.Lock] = {}

    async def _session(self, action: wire.Session) -> wire.Output:
        key = action.channel
        if isinstance(action, wire.Open):
            if key in self.channels or len(self.channels) >= 32:
                raise Problem(429, "channels", "本机 Codex 正忙，请稍后重试。")
            stack = AsyncExitStack()
            rpc = await stack.enter_async_context(self.codex.connect())
            self.channels[key] = (rpc, stack)
            return None
        if isinstance(action, wire.Close):
            if channel := self.channels.pop(key, None):
                await channel[1].aclose()
            return None
        rpc, _ = self.channels[key]
        if isinstance(action, wire.Create):
            thread = await rpc.create(action.title, action.origin, task=action.task)
            # An ID is a validated UUID. Never accept a container-supplied file name or a foreign topic.
            await asyncio.to_thread((self.bindings / thread.id).touch, mode=0o600)
            return thread
        if not isinstance(action, wire.Bound) or not await asyncio.to_thread((self.bindings / action.thread).is_file):
            raise Problem(403, "unbound", "该聊天未由此工作台创建，请核对本机绑定记录。")
        target = action.thread
        if isinstance(action, wire.Resume):
            return await rpc.resume(target)
        if isinstance(action, wire.Rename):
            await rpc.rename(Thread(id=target, title=action.title))
        elif isinstance(action, wire.Inject):
            await rpc.inject(target, action.text)
        elif isinstance(action, wire.Queue):
            return await rpc.queued(target)
        elif isinstance(action, wire.Enqueue):
            return await rpc.enqueue(target, action.key, action.text, references=action.references, task=action.task)
        elif isinstance(action, wire.Start):
            return await rpc.start_queued(target, action.receipt)
        elif isinstance(action, wire.Delete):
            await rpc.delete(target, action.receipt)
        elif isinstance(action, wire.Interrupt):
            await rpc.interrupt(target, action.turn)
        elif isinstance(action, wire.History):
            return await rpc.history(target, after=action.after)
        else:
            raise ValueError("Unhandled desktop request")
        return None

    async def execute(self, call: wire.Call, emit: Callable[[wire.Reply], None]) -> wire.Output:
        def preview(text: str) -> None:
            emit(wire.Reply(id=call.id, body=wire.Chunk(text=text)))

        def report(actual: ModelState) -> None:
            emit(wire.Reply(id=call.id, body=wire.Configured(actual=actual)))

        def record(thread: Thread, status: Progress) -> None:
            emit(wire.Reply(id=call.id, body=wire.Recorded(thread=thread, status=status)))

        action = call.action
        if self.service == "gateway":
            if not isinstance(action, wire.Direct) or action.agent not in self.direct:
                raise Problem(403, "route", "网关仅允许已启用的 ACP 直连路由。")
            return await self.direct[action.agent].invoke(action.question)
        if isinstance(action, wire.Review | wire.Discuss | wire.InspectModels):
            if action.agent not in self.enabled:
                raise Problem(422, "unknown_agent", "助手未启用。")
            if isinstance(action, wire.InspectModels):
                return await self.pool.inspect(action.agent)
            if isinstance(action, wire.Discuss):
                return await self.pool.discuss(
                    action.agent, action.text, preview, task=action.task, preset=action.preset, report=report
                )
            return await self.pool.run(
                action.agent,
                action.session,
                action.question,
                action.cold,
                preview,
                task=action.task,
                preset=action.preset,
                report=report,
            )
        if isinstance(action, wire.Search):
            return await self.codex.list_threads(action.query, action.cursor)
        if isinstance(action, wire.Deliver):
            if action.exchange.status != "completed" or action.delivery not in action.exchange.deliveries:
                raise ValueError("Invalid delivery")
            await self.codex.deliver(action.exchange, action.delivery, record, origin=action.origin)
            return None
        if isinstance(action, wire.Session):
            key = action.channel
            lock = self.locks.setdefault(key, asyncio.Lock())
            try:
                async with lock:
                    return await self._session(action)
            finally:
                if key not in self.channels and not lock.locked():
                    self.locks.pop(key, None)
        raise Problem(403, "operation", "工作台不支持该操作。")

    async def _handle(self, call: wire.Call, writer: asyncio.StreamWriter) -> None:
        def emit(reply: wire.Reply) -> None:
            writer.write(wire.encode(reply))

        try:
            value = await self.execute(call, emit)
            emit(wire.Reply(id=call.id, body=wire.Done(value=value)))
        except Problem as exc:
            emit(wire.Reply(id=call.id, body=wire.Error(status=exc.status, failure=exc.failure)))
        except Exception as exc:
            if isinstance(call.action, wire.Review | wire.Discuss | wire.Direct | wire.InspectModels):
                problem = acp_problem(exc)
            else:
                problem = Problem(502, "desktop_failed", "本机调用未确认，请核对操作记录。")
            logger.warning(
                "Desktop request=%s op=%s failure=%s error=%s",
                call.id,
                call.action.op,
                problem.failure.code,
                type(exc).__name__,
            )
            emit(wire.Reply(id=call.id, body=wire.Error(status=problem.status, failure=problem.failure)))
        await writer.drain()

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(wire.encode(self.hello))
        async with asyncio.timeout(15):
            await writer.drain()
            if wire.Hello.model_validate_json(await reader.readline()) != self.hello:
                raise ValueError("Incompatible desktop connection")
        jobs: dict[str, asyncio.Task[None]] = {}

        def discard(key: str, _: asyncio.Task[None]) -> None:
            jobs.pop(key, None)

        try:
            async with asyncio.TaskGroup() as tasks:
                try:
                    while line := await reader.readline():
                        call = wire.Call.model_validate_json(line)
                        if isinstance(call.action, wire.Cancel):
                            if active := jobs.get(call.id):
                                active.cancel()
                        elif call.id in jobs or len(jobs) >= 96:
                            raise ValueError("Unexpected desktop request count")
                        else:
                            task = tasks.create_task(self._handle(call, writer))
                            jobs[call.id] = task
                            task.add_done_callback(partial(discard, call.id))
                finally:
                    for job in jobs.values():
                        job.cancel()
        finally:
            await asyncio.gather(*(stack.aclose() for _, stack in self.channels.values()), self.pool.close())
            self.channels.clear()
            self.locks.clear()
