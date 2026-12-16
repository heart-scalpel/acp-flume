"""Atomic configuration snapshots and runtime generations."""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI

from sluice.agent_protocol import AgentFactory, EventRecorder, RuntimeBuilder, RuntimeBundle
from sluice.config import AppConfig
from sluice.config.nacos import ConfigDocument, NacosConfigClient, NacosConfiguration, parse_nacos_config
from sluice.core.logging import set_log_level
from sluice.core.observability import RunTelemetry

logger = logging.getLogger(__name__)
_RESTART_FIELDS = ("database", "deployment", "run_ownership", "stream_bridge")


@dataclass(eq=False, slots=True)
class _Generation:
    number: int
    snapshot: NacosConfiguration
    bundle: RuntimeBundle
    owner_task: asyncio.Task[None]
    close_event: asyncio.Event
    leases: int = 0
    retiring: bool = False


class RuntimeLease:
    """A Run-scoped reference to one immutable runtime generation."""

    def __init__(self, manager: RuntimeGenerationManager, generation: _Generation):
        self._manager = manager
        self._generation = generation
        self._released = False

    @property
    def factories(self):
        return self._generation.bundle.factories

    @property
    def app_config(self) -> AppConfig:
        return self._generation.snapshot.app

    @property
    def event_recorder(self) -> RunTelemetry:
        return self._generation.bundle.event_recorder

    async def release(self) -> None:
        if not self._released:
            self._released = True
            await self._manager.release(self._generation)


class RuntimeGenerationManager:
    """Swap runtime resources atomically while retaining old generations for active Runs."""

    def __init__(self, builder: RuntimeBuilder):
        self.builder = builder
        self._lock = asyncio.Lock()
        self._replace_lock = asyncio.Lock()
        self._current: _Generation | None = None
        self._retired: set[_Generation] = set()
        self._closing: set[asyncio.Task[None]] = set()
        self._next_number = 1
        self._closed = False

    async def _build(self, snapshot: NacosConfiguration) -> _Generation:
        """Start a builder owner task so enter/exit share one task context.

        Async context managers that use ContextVar tokens must be exited in
        the task that entered them.  Keeping a small owner task alive for each
        generation lets a Run release its lease from any task without breaking
        those tokens.
        """
        loop = asyncio.get_running_loop()
        ready: asyncio.Future[RuntimeBundle] = loop.create_future()
        close_event = asyncio.Event()

        async def owner() -> None:
            stack = AsyncExitStack()
            try:
                bundle = await stack.enter_async_context(self.builder(snapshot))
                if not isinstance(bundle, RuntimeBundle):
                    raise TypeError("runtime_builder must yield RuntimeBundle")
                if not ready.done():
                    ready.set_result(bundle)
                await close_event.wait()
            except BaseException as error:
                if not ready.done():
                    ready.set_exception(error)
                raise
            finally:
                await stack.aclose()

        owner_task = asyncio.create_task(owner(), name=f"runtime-generation:{self._next_number}")
        try:
            bundle = await ready
        except BaseException:
            close_event.set()
            try:
                await owner_task
            except BaseException:
                pass
            raise
        generation = _Generation(
            self._next_number,
            snapshot,
            bundle,
            owner_task,
            close_event,
        )
        self._next_number += 1
        return generation

    async def start(self, snapshot: NacosConfiguration) -> RuntimeBundle:
        async with self._replace_lock:
            generation = await self._build(snapshot)
            async with self._lock:
                if self._closed:
                    await self._close_generation(generation)
                    raise RuntimeError("Runtime generation manager is closed")
                self._current = generation
            return generation.bundle

    async def replace(self, snapshot: NacosConfiguration) -> bool:
        """Build first, then atomically publish a new generation."""
        async with self._replace_lock:
            if self._closed:
                return False
            generation = await self._build(snapshot)
            async with self._lock:
                old = self._current
                self._current = generation
                if old is not None:
                    old.retiring = True
                    if old.leases:
                        self._retired.add(old)
                    else:
                        self._close_in_background(old)
            return True

    async def acquire(self) -> RuntimeLease:
        async with self._lock:
            if self._closed or self._current is None:
                raise RuntimeError("Runtime generation is unavailable")
            self._current.leases += 1
            return RuntimeLease(self, self._current)

    @property
    def current_bundle(self) -> RuntimeBundle:
        if self._current is None:
            raise RuntimeError("Runtime generation is unavailable")
        return self._current.bundle

    async def release(self, generation: _Generation) -> None:
        close = False
        async with self._lock:
            if generation.leases:
                generation.leases -= 1
            close = generation.retiring and generation.leases == 0
            if close:
                self._retired.discard(generation)
                self._close_in_background(generation)

    def _close_in_background(self, generation: _Generation) -> None:
        """Close a retired generation outside the releasing Run or reload task.

        Builder cleanup may be slow; it must not delay Run finalization or be
        interrupted when the task that dropped the last lease is cancelled.
        """
        task = asyncio.create_task(
            self._close_quietly(generation), name=f"runtime-generation-close:{generation.number}",
        )
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def _close_quietly(self, generation: _Generation) -> None:
        try:
            await self._close_generation(generation)
        except Exception as error:
            logger.warning("Retired runtime generation close failed (%s)", type(error).__name__)

    async def _close_generation(self, generation: _Generation) -> None:
        """Signal the owner task and await context-manager cleanup."""
        generation.close_event.set()
        await generation.owner_task

    async def close(self) -> None:
        """Stop new leases and close only generations with no active Runs.

        Retired generations with active leases remain usable until their Runs
        release them.  This is essential during bounded shutdown: tearing down
        an Agent or recorder context while an in-flight Run still references it
        can corrupt finalization and lose telemetry.
        """
        async with self._replace_lock:
            async with self._lock:
                if self._closed:
                    return
                self._closed = True
                generations = list(self._retired)
                if self._current is not None:
                    generations.append(self._current)
                self._retired.clear()
                self._current = None
                to_close: list[_Generation] = []
                for generation in generations:
                    generation.retiring = True
                    if generation.leases:
                        self._retired.add(generation)
                    else:
                        to_close.append(generation)
            for generation in to_close:
                try:
                    await self._close_generation(generation)
                except Exception as error:
                    logger.warning("Runtime generation close failed (%s)", type(error).__name__)
            if self._closing:
                await asyncio.gather(*self._closing, return_exceptions=True)


class ConfigReloader:
    """Reload complete Nacos snapshots and coordinate runtime generations."""

    def __init__(self, app: FastAPI, client: NacosConfigClient, runtime_manager: RuntimeGenerationManager):
        self.app = app
        self.client = client
        self.runtime_manager = runtime_manager
        self.current: AppConfig | None = None
        self.revision = ""
        self._rejected_revision = ""
        self.configuration: NacosConfiguration | None = None
        self._watcher: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    async def apply(self, document: ConfigDocument) -> bool:
        async with self._lock:
            # A rejected revision is not retried on every poll; publishing a
            # new Nacos revision is the way to recover.
            if document.revision in {self.revision, self._rejected_revision}:
                return False
            try:
                candidate = parse_nacos_config(
                    document.content,
                    extra_documents=document.extra_documents,
                    revision=document.revision,
                )
            except Exception:
                self._rejected_revision = document.revision
                raise
            return await self._apply_locked(candidate)

    async def apply_configuration(self, candidate: NacosConfiguration) -> bool:
        """Apply an already parsed snapshot, such as the one read at startup."""
        async with self._lock:
            if candidate.revision in {self.revision, self._rejected_revision}:
                return False
            return await self._apply_locked(candidate)

    async def _apply_locked(self, candidate: NacosConfiguration) -> bool:
        revision = candidate.revision
        try:
            config = candidate.app
            previous = self.current
            if self.configuration is not None and (
                candidate.settings.model_dump() != self.configuration.settings.model_dump()
            ):
                raise ValueError("Process configuration changes require a restart")
            if previous is not None and any(
                getattr(config, field) != getattr(previous, field) for field in _RESTART_FIELDS
            ):
                raise ValueError("Infrastructure configuration changes require a restart")
        except Exception:
            self._rejected_revision = revision
            raise
        try:
            replaced = await self.runtime_manager.replace(candidate)
        except Exception as error:
            self._rejected_revision = revision
            logger.error(
                "Runtime generation build failed; keeping current configuration until the "
                "Nacos revision changes (%s)",
                type(error).__name__,
            )
            return False
        if not replaced:
            return False
        self.current = config
        self.configuration = candidate
        self.revision = revision
        self.app.state.app_config = config
        self.app.state.config_snapshot = candidate
        bundle = self.runtime_manager.current_bundle
        self.app.state.gateway_runtime = bundle
        self.app.state.event_recorder = bundle.event_recorder
        set_log_level(config.logging.level)
        logger.info("Application configuration loaded (revision=%s)", revision[:12])
        return True

    def start_watch(self) -> None:
        if self._watcher is None or self._watcher.done():
            self._watcher = asyncio.create_task(self._watch(), name="nacos-config-watch")

    async def stop_watch(self) -> None:
        if self._watcher is not None:
            self._watcher.cancel()
            with suppress(asyncio.CancelledError):
                await self._watcher
            self._watcher = None

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(self.client.settings.poll_seconds)
            try:
                await self.apply(await self.client.fetch_snapshot())
            except Exception as error:
                logger.warning(
                    "Nacos reload failed; keeping current configuration (%s)",
                    type(error).__name__,
                )


def fixed_runtime_builder(factories: dict[str, AgentFactory] | Any) -> RuntimeBuilder:
    """Adapt fixed injected factories to the RuntimeBuilder protocol."""

    @asynccontextmanager
    async def build(_snapshot: NacosConfiguration):
        yield RuntimeBundle(factories=factories, event_recorder=EventRecorder())

    return build
