"""Coalesce adjacent ``message.delta`` events before they reach the stream bridge."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from sluice.events import EventType, StableEvent

Publish = Callable[[StableEvent], Awaitable[None]]


def _split_delta(event: StableEvent) -> tuple[dict[str, Any], str] | None:
    if event.type is not EventType.MESSAGE_DELTA:
        return None
    delta = event.data.get("delta")
    if not isinstance(delta, str):
        return None
    return {key: value for key, value in event.data.items() if key != "delta"}, delta


class DeltaCoalescer:
    """Throttle adjacent deltas that share every field except ``delta``.

    The first delta of a segment is published immediately, so first-token
    latency is unchanged. Later deltas of the same segment are buffered and
    published no later than one window after the first buffered delta, however
    quickly the Agent keeps producing them (the timer is never restarted).
    Any other event, a change of the non-delta fields, ``flush()`` or
    ``aclose()`` publishes the buffer first, so event order is preserved.

    Only the lock holder publishes. The timer is therefore never cancelled while
    it is publishing, and a failure inside a timer flush is re-raised by the
    next ``push``/``flush``/``aclose`` call so the supervisor observes it.
    """

    def __init__(self, publish: Publish, window_seconds: float, *, name: str = "delta-flush") -> None:
        self._publish = publish
        self._window = max(0.0, window_seconds)
        self._name = name
        self._lock = asyncio.Lock()
        self._segment: dict[str, Any] | None = None
        self._buffer: list[str] = []
        self._timer: asyncio.Task[None] | None = None
        self._deferred_error: Exception | None = None

    async def push(self, event: StableEvent) -> None:
        parts = _split_delta(event) if self._window > 0 else None
        async with self._lock:
            self._raise_deferred()
            if parts is None:
                await self._flush_locked()
                self._segment = None
                await self._publish(event)
                return
            fields, delta = parts
            if fields != self._segment:
                await self._flush_locked()
                self._segment = fields
                await self._publish(event)
                return
            self._buffer.append(delta)
            if self._timer is None:
                self._timer = asyncio.create_task(self._flush_after_window(), name=self._name)

    async def flush(self) -> None:
        async with self._lock:
            self._raise_deferred()
            await self._flush_locked()

    async def aclose(self) -> None:
        """Publish anything buffered and stop the timer. Safe to call repeatedly."""

        timer = self._timer
        try:
            async with self._lock:
                self._raise_deferred()
                await self._flush_locked()
        finally:
            if timer is not None and not timer.done():
                timer.cancel()
            if timer is not None:
                with suppress(asyncio.CancelledError):
                    await timer

    async def _flush_locked(self) -> None:
        timer, self._timer = self._timer, None
        if timer is not None and timer is not asyncio.current_task():
            # The timer is sleeping or waiting for this lock; it is never mid-publish.
            timer.cancel()
        if not self._buffer:
            return
        delta = "".join(self._buffer)
        self._buffer.clear()
        await self._publish(StableEvent(EventType.MESSAGE_DELTA, {**(self._segment or {}), "delta": delta}))

    async def _flush_after_window(self) -> None:
        await asyncio.sleep(self._window)
        async with self._lock:
            if self._timer is not asyncio.current_task():
                return
            try:
                await self._flush_locked()
            except Exception as exc:
                self._deferred_error = exc

    def _raise_deferred(self) -> None:
        error, self._deferred_error = self._deferred_error, None
        if error is not None:
            raise error
