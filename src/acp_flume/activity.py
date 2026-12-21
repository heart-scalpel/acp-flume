"""Bound active ACP work and inhibit idle system sleep while it runs on macOS."""

import asyncio
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Literal

logger = logging.getLogger(__name__)


class _IdleSleep:
    """One host assertion shared by concurrent tasks, including desk and gateway."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.users = 0
        self.process: subprocess.Popen[bytes] | None = None

    def acquire(self) -> None:
        with self.lock:
            self.users += 1
            if self.process is not None:
                if self.process.poll() is None:
                    return
                logger.warning("Idle sleep assertion exited early status=%s", self.process.returncode)
                self.process = None
            try:
                # -w also releases the assertion on abrupt host exit. Leave display sleep alone.
                self.process = subprocess.Popen(
                    ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    env={},
                )
            except OSError as exc:
                logger.warning("Cannot prevent idle sleep error=%s errno=%s", type(exc).__name__, exc.errno)

    def release(self) -> subprocess.Popen[bytes] | None:
        with self.lock:
            self.users -= 1
            if self.users or self.process is None:
                return None
            process, self.process = self.process, None
            if process.poll() is not None:
                logger.warning("Idle sleep assertion exited early status=%s", process.returncode)
                return None
            process.terminate()
            return process


def _reap(process: subprocess.Popen[bytes]) -> None:
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        logger.warning("Idle sleep assertion did not stop, killing helper pid=%s", process.pid)
        process.kill()
        process.wait()


_sleep = _IdleSleep()


@asynccontextmanager
async def prevent_idle_sleep() -> AsyncIterator[None]:
    """Hold the host assertion for one active task, regardless of which API is driving it."""
    if sys.platform != "darwin":
        yield
        return
    _sleep.acquire()
    try:
        yield
    finally:
        # Release before any await. A second cancellation must not strand a queued executor job.
        if (process := _sleep.release()) is not None:
            loop = asyncio.get_running_loop()
            await asyncio.shield(loop.run_in_executor(None, _reap, process))


def _sleep_time() -> float:
    """On Darwin only the first raw clock includes sleep. Wall clock changes affect neither."""
    if sys.platform != "darwin":
        return 0
    return time.clock_gettime(time.CLOCK_MONOTONIC_RAW) - time.clock_gettime(time.CLOCK_UPTIME_RAW)


class ACPTimeout(TimeoutError):
    def __init__(self, reason: Literal["queue", "startup", "idle", "limit"], *, slept: bool = False) -> None:
        self.reason = reason
        self.slept = slept
        super().__init__(f"ACP timeout ({reason})")


@asynccontextmanager
async def working(window: float, *, maximum: float | None = None) -> AsyncIterator[Callable[[], None]]:
    """Start after admission. Only progress reported by the active prompt renews the idle deadline."""
    loop = asyncio.get_running_loop()
    start = loop.time()
    end = start + (maximum if maximum is not None else 3 * window)
    timer = asyncio.timeout_at(min(start + window, end))
    sleeping = _sleep_time()
    running = True
    dispatched = False

    def progress() -> None:
        nonlocal dispatched
        dispatched = True
        now = loop.time()
        deadline = timer.when()
        if running and deadline is not None and now < deadline < end and not timer.expired():
            timer.reschedule(min(now + window, end))

    async with prevent_idle_sleep():
        try:
            async with timer:
                yield progress
        except TimeoutError as exc:
            slept = _sleep_time() - sleeping >= 1
            if timer.expired():
                if not dispatched:
                    raise ACPTimeout("startup", slept=slept) from None
                raise ACPTimeout("limit" if timer.when() == end else "idle", slept=slept) from None
            if slept and isinstance(exc, ACPTimeout):
                raise ACPTimeout(exc.reason, slept=True) from None
            raise
        finally:
            running = False
