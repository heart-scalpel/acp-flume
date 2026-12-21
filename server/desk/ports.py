"""Operations the workspace needs from the user's logged-in desktop."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Literal, Protocol

from .models import ChatTurn, Delivery, Exchange, HarnessCatalog, ModelState, Preset, ProjectTask, Thread, Threads

type Progress = Literal["sending", "queued", "sent"]
type Recorder = Callable[[Thread, Progress], None]
type ModelReporter = Callable[[ModelState], None]


class Reviewers(Protocol):
    async def inspect(self, agent: str) -> HarnessCatalog: ...

    async def discuss(
        self,
        agent: str,
        text: str,
        on_text: Callable[[str], None],
        *,
        task: ProjectTask | None = None,
        preset: Preset | None = None,
        report: ModelReporter | None = None,
    ) -> str: ...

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
    ) -> str: ...

    async def close(self) -> None: ...


class Channel(Protocol):
    async def create(self, title: str, origin: str | None, *, task: ProjectTask | None = None) -> Thread: ...
    async def rename(self, thread: Thread) -> None: ...
    async def resume(self, thread_id: str) -> bool: ...
    async def inject(self, thread_id: str, text: str) -> None: ...
    async def queued(self, thread_id: str) -> dict[str, str]: ...
    async def enqueue(
        self, thread_id: str, key: str, text: str, *, references: str = "", task: ProjectTask | None = None
    ) -> str: ...
    async def start_queued(self, thread_id: str, receipt: str) -> str: ...
    async def delete(self, thread_id: str, receipt: str) -> None: ...
    async def interrupt(self, thread_id: str, turn_id: str) -> None: ...
    async def history(self, thread_id: str, *, after: str | None = None) -> list[ChatTurn]: ...


class Desktop(Protocol):
    port: int

    def connect(self) -> AbstractAsyncContextManager[Channel]: ...
    async def list_threads(self, search: str, cursor: str | None) -> Threads: ...
    async def deliver(
        self, turn: Exchange, delivery: Delivery, record: Recorder, *, origin: str | None = None
    ) -> None: ...
