"""Container side of the desktop link. Disconnection fails outstanding calls without replay."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from pydantic import TypeAdapter

from server.desk.models import Problem
from server.desk.ports import ModelReporter, Recorder

from . import SOCKET
from . import protocol as wire

logger = logging.getLogger(__name__)


def offline() -> Problem:
    return Problem(503, "bridge_offline", "本机连接程序未就绪，请运行 make docker-up 并核对已有操作。")


def lost() -> Problem:
    return Problem(503, "bridge_lost", "本机连接已断开，操作结果待核对，不会自动重发。")


@dataclass
class _Pending:
    action: wire.Operation
    future: asyncio.Future[wire.Output]
    preview: Callable[[str], None] | None
    record: Recorder | None
    report: ModelReporter | None

    def receive(self, reply: wire.Reply) -> None:
        body = reply.body
        if self.future.done():
            return
        if isinstance(body, wire.Error):
            self.future.set_exception(Problem(body.status, body.failure.code, body.failure.message))
        elif isinstance(body, wire.Done):
            self.future.set_result(body.value)
        elif isinstance(body, wire.Chunk) and self.preview:
            self.preview(body.text)
        elif isinstance(body, wire.Configured) and isinstance(self.action, wire.Review | wire.Discuss):
            if self.report:
                self.report(body.actual)
        elif isinstance(body, wire.Recorded) and self.record:
            self.record(body.thread, body.status)
        else:
            raise ValueError("Unexpected desktop event")


class Bridge:
    def __init__(self, hello: wire.Hello, *, acp_timeout: float = 660) -> None:
        self.hello = hello
        self.acp_timeout = acp_timeout
        self.writer: asyncio.StreamWriter | None = None
        self.pending: dict[str, _Pending] = {}
        self.ready = asyncio.Event()
        self.changed: Callable[[], None] | None = None

    @asynccontextmanager
    async def listen(self, path: str = SOCKET) -> AsyncIterator[None]:
        socket = Path(path)
        await asyncio.to_thread(socket.unlink, missing_ok=True)
        server = await asyncio.start_unix_server(self._accept, path=path, limit=wire.LIMIT)
        await asyncio.to_thread(socket.chmod, 0o600)
        try:
            async with server:
                yield
        finally:
            await asyncio.to_thread(socket.unlink, missing_ok=True)
            await self.close()

    async def close(self) -> None:
        writer = self.writer
        self._disconnect()
        if writer:
            with suppress(ConnectionError):
                await writer.wait_closed()

    def _disconnect(self) -> None:
        self.ready.clear()
        if self.writer:
            self.writer.close()
            self.writer = None
            if self.changed:
                self.changed()
        for item in self.pending.values():
            if not item.future.done():
                item.future.set_exception(lost())
        self.pending.clear()

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(10):
                hello = wire.Hello.model_validate_json(await reader.readline())
            if self.writer or hello != self.hello:
                logger.warning("Rejected duplicate or incompatible desktop worker")
                return
            writer.write(wire.encode(hello))
            await writer.drain()
            self.writer = writer
            self.ready.set()
            if self.changed:
                self.changed()
            while line := await reader.readline():
                reply = wire.Reply.model_validate_json(line)
                if pending := self.pending.get(reply.id):
                    pending.receive(reply)
        except (ValueError, OSError) as exc:
            logger.warning("Desktop link closed: %s", type(exc).__name__)
        finally:
            if writer is self.writer:
                self._disconnect()
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()

    async def call[T](
        self,
        action: wire.Operation,
        adapter: TypeAdapter[T],
        *,
        preview: Callable[[str], None] | None = None,
        record: Recorder | None = None,
        report: ModelReporter | None = None,
    ) -> T:
        if not self.ready.is_set():
            try:
                async with asyncio.timeout(15):
                    await self.ready.wait()
            except TimeoutError:
                raise offline() from None
        writer = self.writer
        if not writer:
            raise offline()
        if len(self.pending) >= 96:
            raise Problem(429, "bridge_busy", "本机请求过多，请稍后重试。")
        call = wire.Call(action=action)
        future: asyncio.Future[wire.Output] = asyncio.get_running_loop().create_future()
        self.pending[call.id] = _Pending(action, future, preview, record, report)
        task = isinstance(action, wire.Review | wire.Discuss | wire.Direct)
        try:
            async with asyncio.timeout(self.acp_timeout if task else 660):
                writer.write(wire.encode(call))
                await writer.drain()
                return adapter.validate_python(await future, strict=True)
        except (asyncio.CancelledError, TimeoutError) as exc:
            if writer is self.writer:
                writer.write(wire.encode(wire.Call(id=call.id, action=wire.Cancel())))
            if isinstance(exc, TimeoutError):
                raise Problem(504, "bridge_timeout", "等待本机响应超时，请核对原任务，未自动重发。") from exc
            raise
        except OSError as exc:
            raise lost() from exc
        finally:
            self.pending.pop(call.id, None)
