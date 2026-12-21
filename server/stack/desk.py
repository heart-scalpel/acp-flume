"""Run the regular workspace in Docker, with local storage and a desktop-backed CLI pool."""

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from pydantic import TypeAdapter

from server.desk.app import workspace_app
from server.desk.models import (
    ChatTurn,
    Delivery,
    Exchange,
    HarnessCatalog,
    Preset,
    Problem,
    ProjectTask,
    Thread,
    Threads,
    uid,
)
from server.desk.ports import ModelReporter, Recorder
from server.desk.service import Desk
from server.desk.store import Store

from . import protocol as wire
from .bridge import Bridge
from .config import PublicConfig

logger = logging.getLogger(__name__)
_EMPTY: TypeAdapter[None] = TypeAdapter(type(None))
_TEXT = TypeAdapter(str)
_BOOL = TypeAdapter(bool)
_THREAD = TypeAdapter(Thread)
_THREADS = TypeAdapter(Threads)
_HISTORY = TypeAdapter(list[ChatTurn])
_QUEUE = TypeAdapter(dict[str, str])
_CATALOG = TypeAdapter(HarnessCatalog)


class RemoteReviewers:
    def __init__(self, bridge: Bridge) -> None:
        self.bridge = bridge

    async def inspect(self, agent: str) -> HarnessCatalog:
        return await self.bridge.call(wire.InspectModels(agent=agent), _CATALOG)

    async def discuss(
        self,
        agent: str,
        text: str,
        on_text: Callable[[str], None],
        *,
        task: ProjectTask | None = None,
        preset: Preset | None = None,
        report: ModelReporter | None = None,
    ) -> str:
        action = wire.Discuss(agent=agent, text=text, task=task, preset=preset)
        return await self.bridge.call(action, _TEXT, preview=on_text, report=report)

    async def run(
        self,
        agent: str,
        session: str,
        question: str,
        cold: str,
        on_text: Callable[[str], None],
        *,
        task: ProjectTask | None = None,
        preset: Preset | None = None,
        report: ModelReporter | None = None,
    ) -> str:
        action = wire.Review(agent=agent, session=session, question=question, cold=cold, task=task, preset=preset)
        return await self.bridge.call(action, _TEXT, preview=on_text, report=report)

    async def close(self) -> None:
        await self.bridge.close()


class RemoteChannel:
    def __init__(self, bridge: Bridge, key: str) -> None:
        self.bridge = bridge
        self.key = key

    async def create(self, title: str, origin: str | None, *, task: ProjectTask | None = None) -> Thread:
        return await self.bridge.call(
            wire.Create(channel=self.key, title=title[:100], origin=origin, task=task), _THREAD
        )

    async def rename(self, thread: Thread) -> None:
        await self.bridge.call(wire.Rename(channel=self.key, thread=thread.id, title=thread.title), _EMPTY)

    async def resume(self, thread_id: str) -> bool:
        return await self.bridge.call(wire.Resume(channel=self.key, thread=thread_id), _BOOL)

    async def inject(self, thread_id: str, text: str) -> None:
        await self.bridge.call(wire.Inject(channel=self.key, thread=thread_id, text=text), _EMPTY)

    async def queued(self, thread_id: str) -> dict[str, str]:
        return await self.bridge.call(wire.Queue(channel=self.key, thread=thread_id), _QUEUE)

    async def enqueue(
        self, thread_id: str, key: str, text: str, *, references: str = "", task: ProjectTask | None = None
    ) -> str:
        return await self.bridge.call(
            wire.Enqueue(channel=self.key, thread=thread_id, key=key, text=text, references=references, task=task),
            _TEXT,
        )

    async def start_queued(self, thread_id: str, receipt: str) -> str:
        return await self.bridge.call(wire.Start(channel=self.key, thread=thread_id, receipt=receipt), _TEXT)

    async def delete(self, thread_id: str, receipt: str) -> None:
        await self.bridge.call(wire.Delete(channel=self.key, thread=thread_id, receipt=receipt), _EMPTY)

    async def interrupt(self, thread_id: str, turn_id: str) -> None:
        await self.bridge.call(wire.Interrupt(channel=self.key, thread=thread_id, turn=turn_id), _EMPTY)

    async def history(self, thread_id: str, *, after: str | None = None) -> list[ChatTurn]:
        return await self.bridge.call(wire.History(channel=self.key, thread=thread_id, after=after), _HISTORY)


class RemoteDesktop:
    def __init__(self, bridge: Bridge, port: int) -> None:
        self.bridge = bridge
        self.port = port

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[RemoteChannel]:
        key = uid()
        writer = self.bridge.writer
        try:
            await self.bridge.call(wire.Open(channel=key), _EMPTY)
            writer = self.bridge.writer
            yield RemoteChannel(self.bridge, key)
        finally:
            if writer and writer is self.bridge.writer:
                try:
                    await self.bridge.call(wire.Close(channel=key), _EMPTY)
                except Problem as exc:
                    logger.warning("Closing desktop channel: %s", exc.failure.code)

    async def list_threads(self, search: str, cursor: str | None) -> Threads:
        return await self.bridge.call(wire.Search(query=search, cursor=cursor), _THREADS)

    async def deliver(self, turn: Exchange, delivery: Delivery, record: Recorder, *, origin: str | None = None) -> None:
        await self.bridge.call(wire.Deliver(exchange=turn, delivery=delivery, origin=origin), _EMPTY, record=record)


def create_app(spec: PublicConfig) -> FastAPI:
    bridge = Bridge(spec.hello("desk"), acp_timeout=spec.acp_timeout)

    @asynccontextmanager
    async def open_desk() -> AsyncIterator[Desk]:
        async with bridge.listen():
            desk = Desk(
                Store(Path("/data/sessions.sqlite3")),
                [r.agent for r in spec.routes],
                RemoteReviewers(bridge),
                RemoteDesktop(bridge, spec.port),
            )
            bridge.changed = desk.notify
            try:
                yield desk
            finally:
                bridge.changed = None
                await desk.close()

    return workspace_app(open_desk, linked=bridge.ready.is_set)


if __name__ == "__main__":
    uvicorn.run(
        create_app(PublicConfig.read()),
        host="0.0.0.0",
        port=2028,
        proxy_headers=False,
        access_log=False,
        timeout_graceful_shutdown=5,
    )
