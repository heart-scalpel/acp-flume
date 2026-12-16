import asyncio
import copy
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from sluice.core.ids import new_run_id
from sluice.events import StableEvent
from sluice.readiness import GatewayReadiness
from sluice.runs.schemas import TERMINAL_RUN_STATUSES, DisconnectMode, RunStatus
from sluice.runs.store import RunStore, StoredRun
from sluice.runs.store.base import OwnershipLostError, RunCancelledError, RunRecoveryRequired
from sluice.streaming import StreamBridge

logger = logging.getLogger(__name__)
_RECOVERY_IO_TIMEOUT_SECONDS = 5
# After an unconfirmed renewal, retry soon instead of waiting a full heartbeat:
# a full heartbeat leaves room for only two attempts within one lease.
_LEASE_RETRY_SECONDS = 1.0


def _consume_task_result(task: asyncio.Task[None]) -> None:
    if not task.cancelled():
        task.exception()


@dataclass(slots=True)
class RunRecord:
    stored: StoredRun
    task: asyncio.Task[None] | None = None
    start_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    abort_event: asyncio.Event = field(default_factory=asyncio.Event)
    stream_delivery_failed: bool = False
    ownership_lost: bool = False
    lease_deadline: float = 0
    runtime_lease: Any | None = None
    # Loop time of the last confirmed Redis write; each one also refreshes the TTL.
    stream_touched_at: float | None = None

    @property
    def run_id(self) -> str:
        return self.stored.run_id


class RunManager:
    """Owns process-local run tasks while the RunStore owns durable truth."""

    def __init__(self, store: RunStore) -> None:
        self._store = store
        # Checking ``_closing`` before an awaited store write leaves a window
        # where shutdown can start and the write can still admit a new durable
        # Run.  Shutdown therefore waits for in-flight admissions to become
        # visible locally; admissions themselves still run concurrently.
        self._admissions_in_flight = 0
        self._admissions_idle = asyncio.Event()
        self._admissions_idle.set()
        self._records: dict[str, RunRecord] = {}
        self._shutdown_tasks: set[asyncio.Task[None]] = set()
        self._closing = False
        self._deployment_gate_lost = False
        self._coordination_tasks: set[asyncio.Task[None]] = set()
        self._cleanup_tasks: set[asyncio.Task[None]] = set()
        self._bridge: StreamBridge | None = None
        self._cleanup_delay = 600.0
        self._lease_keeper: asyncio.Task[None] | None = None
        self._stream_refresh: asyncio.Task[None] | None = None
        self._stream_refresh_interval: float | None = store.ownership_config.heartbeat_seconds
        self._coordination_stopped = False

    @property
    def accepting(self) -> bool:
        return not self._closing

    @property
    def owned_run_count(self) -> int:
        return sum(1 for record in self._records.values() if not record.ownership_lost)

    async def create(
        self,
        *,
        session_id: str,
        request_id: str,
        agent_route: str,
        platform_input: dict[str, Any],
        business_input: dict[str, Any],
        on_disconnect: DisconnectMode = DisconnectMode.CONTINUE,
        run_id: str | None = None,
        trace_id: str | None = None,
        message_id: str | None = None,
    ) -> RunRecord:
        if self._closing:
            raise RuntimeError("RunManager is shutting down")
        self._admissions_in_flight += 1
        self._admissions_idle.clear()
        try:
            stored = StoredRun(
                run_id=run_id or new_run_id(),
                session_id=session_id,
                request_id=request_id,
                agent_route=agent_route,
                trace_id=trace_id,
                message_id=message_id,
                platform_input=copy.deepcopy(platform_input),
                business_input=copy.deepcopy(business_input),
                on_disconnect=on_disconnect,
            )
            admission_started = asyncio.get_running_loop().time()
            stored = await self._store.create(stored)
            record = RunRecord(
                stored=stored,
                lease_deadline=admission_started + self._store.ownership_config.lease_seconds,
            )
            return record
        finally:
            self._admissions_in_flight -= 1
            if not self._admissions_in_flight:
                self._admissions_idle.set()

    def attach_task(self, record: RunRecord, coroutine: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        """Attach without an await gap after admission, matching invariant."""

        if record.task is not None:
            raise RuntimeError(f"Run already has a task: {record.run_id}")
        task = asyncio.create_task(coroutine, name=f"agent-run:{record.run_id}")
        record.task = task
        self._records[record.run_id] = record
        task.add_done_callback(lambda _: self._records.pop(record.run_id, None))
        task.add_done_callback(_consume_task_result)
        if record.runtime_lease is not None:
            # A task cancelled before its coroutine starts cannot execute the
            # supervisor's finally block, so release its generation here too.
            def release_runtime_lease(_task: asyncio.Task[None]) -> None:
                asyncio.create_task(record.runtime_lease.release())

            task.add_done_callback(release_runtime_lease)
        self._ensure_lease_keeper()
        return task

    async def start(self, record: RunRecord, *, trace_id: str | None = None) -> bool:
        async with record.start_lock:
            if record.abort_event.is_set() or record.stored.status in TERMINAL_RUN_STATUSES:
                return False
            self.require_ownership(record)
            try:
                record.stored = await self._write_state(
                    record,
                    lambda run: self._store.transition_owned(run, RunStatus.RUNNING, trace_id=trace_id),
                    lambda run: run.status is RunStatus.RUNNING,
                )
            except RunCancelledError:
                record.abort_event.set()
                return False
            return True

    async def finish(
        self,
        record: RunRecord,
        *,
        status: RunStatus,
        output: Any = None,
        error: str | None = None,
    ) -> StoredRun:
        if status not in TERMINAL_RUN_STATUSES:
            raise ValueError(f"Expected terminal status, got {status}")
        async with record.start_lock:
            if record.stored.finalized_at is not None:
                return record.stored
            record.stored = await self._write_state(
                record, lambda run: self._store.transition_owned(run, status, output=output, error=error),
                lambda run: run.finalized_at is not None,
            )
            return record.stored

    async def get(self, run_id: str) -> StoredRun | None:
        return await self._store.get(run_id)

    async def get_lifecycle(self, run_id: str) -> tuple[RunStatus, bool] | None:
        return await self._store.get_lifecycle(run_id)

    async def get_active_by_session(self, session_id: str) -> StoredRun | None:
        return await self._store.get_active_by_session(session_id)

    async def get_by_message_id(
        self, message_id: str, *, active_only: bool = False,
    ) -> StoredRun | None:
        return await self._store.get_by_message_id(message_id, active_only=active_only)

    async def request_cancel(self, run_id: str) -> StoredRun:
        stored = await self._store.request_cancel(run_id)
        record = self._records.get(run_id)
        if record is not None and stored.status not in TERMINAL_RUN_STATUSES:
            self._interrupt_owned(record)
        return stored

    async def reconcile_orphaned_runs(self) -> int:
        """Claim stale durable Runs after their owner lease and grace period expire."""

        if self._bridge is None:
            raise RuntimeError("Coordination must be initialized before recovery")
        recovered = 0
        async with asyncio.timeout(_RECOVERY_IO_TIMEOUT_SECONDS):
            candidates = await self._store.expired_candidates()
        for candidate in candidates:
            if self._closing:
                break
            try:
                async with asyncio.timeout(_RECOVERY_IO_TIMEOUT_SECONDS):
                    claimed = await self._store.claim_expired(candidate)
            except Exception as exc:
                logger.warning("Run recovery claim failed for %s (%s)", candidate.run_id, type(exc).__name__)
                continue
            if claimed is None:
                continue
            try:
                await self.close_owned_stream(RunRecord(stored=claimed), self._bridge, recover=True)
            except Exception as exc:
                logger.warning("Run recovery stream close failed for %s (%s)", claimed.run_id, type(exc).__name__)
            recovered += 1
        return recovered

    async def shutdown(self, grace_period_seconds: float) -> None:
        """Bound cancellation writes and Run draining by one shutdown deadline."""

        self._closing = True
        await self._admissions_idle.wait()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + grace_period_seconds
        # The registry is event-loop-local; this snapshot does not yield.
        records = [record for record in self._records.values() if not record.ownership_lost]
        cancellations: set[asyncio.Task[None]] = set()
        for record in records:
            if record.stored.status not in TERMINAL_RUN_STATUSES:
                task = asyncio.create_task(
                    self._cancel_for_shutdown(record.run_id),
                    name=f"run-shutdown:{record.run_id}",
                )
                cancellations.add(task)
                self._shutdown_tasks.add(task)
                task.add_done_callback(self._shutdown_tasks.discard)
                task.add_done_callback(_consume_task_result)
        tasks = cancellations | {
            record.task for record in records if record.task is not None and not record.task.done()
        }
        try:
            if tasks:
                await asyncio.wait(tasks, timeout=max(0.0, deadline - loop.time()))
        finally:
            # Do not wait for cancellation of a stalled store beyond the budget.
            # Retain the helper until it exits, even if its driver delays cancellation.
            for task in cancellations:
                if not task.done():
                    task.cancel()
            unfinished = []
            for record in records:
                task = record.task
                task_active = task is not None and not task.done()
                if record.stored.status not in TERMINAL_RUN_STATUSES or task_active:
                    unfinished.append(record.run_id)
                if task_active:
                    record.abort_event.set()
                    # A pending supervisor must still enter its finally block.
                    if record.stored.status is RunStatus.RUNNING:
                        task.cancel()
                if task is not None:
                    task.add_done_callback(_consume_task_result)
            if unfinished:
                logger.warning(
                    "Run shutdown left unfinished runs (budget %.1fs): %s",
                    grace_period_seconds,
                    ", ".join(unfinished),
                )

    async def _cancel_for_shutdown(self, run_id: str) -> None:
        try:
            await self.request_cancel(run_id)
        except Exception as exc:
            logger.error("Failed to cancel run %s on shutdown (%s)", run_id, type(exc).__name__)

    def _spawn_coordination(self, coroutine: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        task = asyncio.create_task(coroutine, name=name)
        self._coordination_tasks.add(task)
        task.add_done_callback(self._coordination_tasks.discard)
        task.add_done_callback(_consume_task_result)
        return task

    def schedule_cleanup(self, coroutine: Coroutine[Any, Any, None], *, name: str) -> None:
        task = asyncio.create_task(coroutine, name=name)
        self._cleanup_tasks.add(task)
        task.add_done_callback(self._cleanup_tasks.discard)
        task.add_done_callback(_consume_task_result)

    def require_ownership(self, record: RunRecord) -> None:
        if (
            self._deployment_gate_lost or record.ownership_lost
            or asyncio.get_running_loop().time() >= record.lease_deadline
        ):
            self._lose_ownership(record)
            raise OwnershipLostError("Run lease can no longer authorize execution")

    def _interrupt_owned(self, record: RunRecord) -> None:
        record.abort_event.set()
        task = record.task
        if record.stored.status is RunStatus.RUNNING and task and task is not asyncio.current_task():
            task.cancel()

    def _lose_ownership(self, record: RunRecord) -> None:
        if record.ownership_lost:
            return
        record.ownership_lost = True
        self._interrupt_owned(record)

    async def _write_state(
        self, record: RunRecord, write: Callable[[StoredRun], Coroutine[Any, Any, StoredRun]],
        applied: Callable[[StoredRun], bool],
    ) -> StoredRun:
        """Run one fenced PG write; reconcile an ambiguous timeout without repeating side effects."""
        try:
            return await self._owned_io(record, write(record.stored))
        except TimeoutError:
            pass
        try:
            saved = await self._owned_io(record, self._store.read_owned_state(record.stored))
            if applied(saved):
                return saved
            if saved.finalized_at is not None:
                raise OwnershipLostError("Run is already finalized")
            return await self._owned_io(record, write(saved))
        except RunCancelledError:
            raise
        except OwnershipLostError:
            self._lose_ownership(record)
            raise
        except Exception as exc:
            self._lose_ownership(record)
            raise RunRecoveryRequired("Could not confirm the durable Run state") from exc

    async def _owned_io[T](self, record: RunRecord, operation: Coroutine[Any, Any, T]) -> T:
        try:
            self.require_ownership(record)
        except OwnershipLostError:
            operation.close()
            raise
        config = self._store.ownership_config
        budget = min(config.io_timeout_seconds, record.lease_deadline - asyncio.get_running_loop().time())
        try:
            async with asyncio.timeout(budget):
                result = await operation
            self.require_ownership(record)
            return result
        except OwnershipLostError:
            self._lose_ownership(record)
            raise

    async def initialize_stream(self, record: RunRecord, bridge: StreamBridge) -> None:
        async with record.start_lock:
            self.require_ownership(record)
            await self._owned_io(record, bridge.initialize_owned(record.run_id, record.stored.lease_epoch))
            record.stream_touched_at = asyncio.get_running_loop().time()

    async def publish(self, record: RunRecord, bridge: StreamBridge, event: StableEvent) -> None:
        operation = bridge.publish_owned(record.run_id, event, record.stored.lease_epoch)
        if record.stored.finalized_at is None:
            await self._owned_io(record, operation)
        else:
            # The terminal state is committed; the last event is fenced only by the Run ID and epoch in Redis.
            async with asyncio.timeout(self._store.ownership_config.io_timeout_seconds):
                await operation
        record.stream_touched_at = asyncio.get_running_loop().time()

    async def close_owned_stream(
        self, record: RunRecord, bridge: StreamBridge, *, recover: bool = False,
    ) -> None:
        if record.stored.finalized_at is None:
            raise RuntimeError("Stream cannot close before durable terminal state")
        run_id, epoch = record.run_id, record.stored.lease_epoch
        async with asyncio.timeout(self._store.ownership_config.io_timeout_seconds):
            await bridge.end_owned(run_id, epoch, recover=recover or record.stream_delivery_failed)

        async def cleanup():
            try:
                await bridge.cleanup_owned(run_id, epoch, delay=self._cleanup_delay)
            except Exception as exc:
                logger.warning("Stream cleanup failed (%s)", type(exc).__name__)
        self.schedule_cleanup(cleanup(), name=f"stream-cleanup:{record.run_id}")

    def _ensure_lease_keeper(self) -> None:
        if self._coordination_stopped or (self._lease_keeper is not None and not self._lease_keeper.done()):
            return
        self._lease_keeper = self._spawn_coordination(self._keep_leases(), "run-leases")

    async def _keep_leases(self) -> None:
        """Renew every owned Run of this process with one batched store call per heartbeat.

        One statement per heartbeat replaces one per Run, so renewal load no
        longer grows with the number of active Runs.
        """
        config = self._store.ownership_config
        loop = asyncio.get_running_loop()
        delay = config.heartbeat_seconds
        while True:
            await asyncio.sleep(delay)
            started = loop.time()
            confirmed = await self._renew_owned_leases()
            elapsed = loop.time() - started
            delay = max(0.0, config.heartbeat_seconds - elapsed) if confirmed else min(
                _LEASE_RETRY_SECONDS, config.heartbeat_seconds,
            )

    def _lease_candidates(self) -> list[RunRecord]:
        config = self._store.ownership_config
        now = asyncio.get_running_loop().time()
        # Skip leases confirmed less than half a heartbeat ago, such as fresh admissions.
        fresh = config.lease_seconds - config.heartbeat_seconds / 2
        candidates = []
        for record in list(self._records.values()):
            if record.task is None or record.ownership_lost or record.stored.finalized_at is not None:
                continue
            try:
                self.require_ownership(record)
            except OwnershipLostError:
                continue
            if record.lease_deadline - now <= fresh:
                candidates.append(record)
        return candidates

    async def _renew_owned_leases(self) -> bool:
        """Return False only when the store could not confirm the renewal."""
        config = self._store.ownership_config
        loop = asyncio.get_running_loop()
        records = self._lease_candidates()
        if records:
            snapshots = [record.stored for record in records]
            started = loop.time()
            try:
                # An unconfirmed renewal must not extend a deadline, but a transient
                # timeout does not revoke the last lease that PostgreSQL did confirm.
                async with asyncio.timeout(config.io_timeout_seconds):
                    renewed = await self._store.renew_many(snapshots)
            except Exception as exc:
                logger.warning("Run lease renewal failed for %d runs (%s)", len(records), type(exc).__name__)
                return False
            for record, snapshot in zip(records, snapshots, strict=True):
                if record.ownership_lost or record.stored.finalized_at is not None:
                    continue
                if snapshot.run_id not in renewed:
                    self._lose_ownership(record)
                    continue
                lease = renewed[snapshot.run_id]
                if lease is None:
                    continue
                try:
                    self.require_ownership(record)
                except OwnershipLostError:
                    continue
                record.lease_deadline = max(record.lease_deadline, started + config.lease_seconds)
                if lease.cancel_requested_at is not None and record.stored.status not in TERMINAL_RUN_STATUSES:
                    self._interrupt_owned(record)
        self._refresh_idle_streams()
        return True

    def _refresh_idle_streams(self) -> None:
        interval = self._stream_refresh_interval
        if interval is None or self._bridge is None:
            return
        if self._stream_refresh is not None and not self._stream_refresh.done():
            return
        now = asyncio.get_running_loop().time()
        due = [
            record for record in self._records.values()
            if record.task is not None and not record.task.done() and not record.ownership_lost
            and record.stored.finalized_at is None and record.stream_touched_at is not None
            and now - record.stream_touched_at >= interval
        ]
        if due:
            self._stream_refresh = self._spawn_coordination(self._refresh_streams(due), "run-stream-refresh")

    async def _refresh_streams(self, records: list[RunRecord]) -> None:
        async def refresh(record: RunRecord) -> None:
            try:
                await self._owned_io(record, self._bridge.refresh_owned(record.run_id, record.stored.lease_epoch))
                record.stream_touched_at = asyncio.get_running_loop().time()
            except OwnershipLostError:
                pass
            except Exception:
                record.stream_delivery_failed = True

        await asyncio.gather(*(refresh(record) for record in records))

    async def start_coordination(
        self, bridge: StreamBridge, *, gate: AsyncConnection | None = None,
        readiness: GatewayReadiness | None = None, cleanup_delay: float = 600,
        stream_ttl_seconds: float | None = None,
    ) -> None:
        self._bridge = bridge
        self._cleanup_delay = cleanup_delay
        if stream_ttl_seconds is not None:
            # Every confirmed Redis write already refreshes the TTL, so only a
            # stream that stayed quiet for a quarter of it needs a refresh.
            self._stream_refresh_interval = None if stream_ttl_seconds <= 0 else max(
                self._store.ownership_config.heartbeat_seconds, stream_ttl_seconds / 4,
            )
        self._ensure_lease_keeper()
        self._spawn_coordination(self._reconcile_loop(), "run-recovery")
        if gate is not None:
            self._spawn_coordination(self._watch_deployment_gate(gate, readiness), "deployment-gate")

    async def _reconcile_loop(self) -> None:
        while not self._closing:
            try:
                await self.reconcile_orphaned_runs()
            except Exception as exc:
                logger.warning("Run recovery scan failed (%s)", type(exc).__name__)
            await asyncio.sleep(self._store.ownership_config.reconcile_interval_seconds)

    async def _watch_deployment_gate(
        self, gate: AsyncConnection, readiness: GatewayReadiness | None,
    ) -> None:
        # Keep monitoring even when there are no Runs. A healthy execution pool
        # does not prove this separate session still holds its deployment lock.
        interval = self._store.ownership_config.heartbeat_seconds
        while not self._closing:
            await asyncio.sleep(interval)
            if self._closing:
                return
            try:
                async with asyncio.timeout(interval):
                    await gate.execute(text("SELECT 1"))
            except Exception as exc:
                self._deployment_gate_lost = True
                self._closing = True
                if readiness is not None:
                    readiness.accepting = False
                    readiness.deployment_gate_lost = True
                for record in list(self._records.values()):
                    self._lose_ownership(record)
                logger.warning("Deployment gate lost; Gateway stopped admitting Runs (%s)", type(exc).__name__)
                return

    async def stop_coordination(self) -> None:
        self._coordination_stopped = True
        for record in list(self._records.values()):
            if record.stored.finalized_at is None:
                self._lose_ownership(record)
        tasks = list(self._coordination_tasks | self._cleanup_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
