import asyncio
from collections.abc import Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import JSON, Row, and_, case, func, insert, literal, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sluice.config.deployment import RunOwnershipConfig
from sluice.persistence.models import RunRow, SessionRow
from sluice.runs.schemas import ACTIVE_RUN_STATUSES, TERMINAL_RUN_STATUSES, DisconnectMode, RunStatus
from sluice.runs.store import RunConflictError, RunNotFoundError, RunStore, StoredRun
from sluice.runs.store.base import (
    AdmissionBusyError,
    AdmissionUnconfirmedError,
    ExpiredRunCandidate,
    OwnershipLostError,
    RunCancelledError,
    RunLease,
)

# Inputs are fixed at admission. Output becomes immutable once a terminal UPDATE is confirmed.
_OWNED_COLUMNS = tuple(
    c for c in RunRow.__table__.c
    if c.key not in {"platform_input_json", "business_input_json", "stream_gap_detected_at"}
)
# Bounds the bind parameters of one batched lease renewal.
_RENEW_BATCH_SIZE = 500


class SqlAlchemyRunRepository(RunStore):
    """SQLAlchemy-backed durable Run history and admission boundary.

    Every method is one atomic statement, plus a read that explains a write
    which matched no row. The runtime engine commits each statement by itself
    and sets the lock and statement budgets on its connections, so a method
    that ever needs several statements must open its own transaction.
    """

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], *,
        ownership_config: RunOwnershipConfig | None = None, worker_id: str | None = None,
    ) -> None:
        self._session_factory = session_factory
        self.ownership_config = ownership_config or RunOwnershipConfig()
        self.worker_id = worker_id or uuid4().hex

    def _lease(self):
        return func.clock_timestamp() + timedelta(seconds=self.ownership_config.lease_seconds)

    def _owned(self, run_id: str, epoch: int, *, include_finalized: bool = False):
        unexpired = RunRow.lease_expires_at > func.clock_timestamp()
        lease = (
            or_(RunRow.finalized_at.is_not(None), unexpired) if include_finalized
            else and_(RunRow.finalized_at.is_(None), unexpired)
        )
        return (
            RunRow.run_id == run_id, RunRow.owner_worker_id == self.worker_id,
            RunRow.lease_epoch == epoch, lease,
        )

    @asynccontextmanager
    async def _session(self):
        try:
            async with self._session_factory() as session:
                yield session
        except PoolTimeout as exc:
            raise TimeoutError("Run store connection pool timed out") from exc
        except DBAPIError as exc:
            if _is_db_timeout(exc) or exc.connection_invalidated:
                raise TimeoutError("Run store command timed out") from exc
            raise

    async def create(self, run: StoredRun) -> StoredRun:
        values = _values_from_stored(run)
        if run.status in TERMINAL_RUN_STATUSES:
            values.update(finalized_at=run.updated_at, stream_state="closed_with_gap")
        else:
            values.update(owner_worker_id=self.worker_id, lease_epoch=1, lease_expires_at=self._lease())
        # A data-modifying CTE runs to completion before the Run row's foreign
        # key is checked, so the session and its Run are admitted in one statement.
        ensure_session = (
            pg_insert(SessionRow).values(session_id=run.session_id, created_at=datetime.now(UTC))
            .on_conflict_do_nothing(index_elements=[SessionRow.session_id]).cte("ensure_session")
        )
        statement = insert(RunRow).values(**values).add_cte(ensure_session).returning(RunRow.lease_expires_at)
        try:
            async with self._session_factory() as session:
                # Checkout separately so only a failure before INSERT is advertised as retryable.
                try:
                    await session.connection()
                except (PoolTimeout, TimeoutError, ConnectionError) as exc:
                    raise AdmissionBusyError from exc
                except DBAPIError as exc:
                    if exc.connection_invalidated or _is_db_timeout(exc):
                        raise AdmissionBusyError from exc
                    raise
                try:
                    lease_expires_at = (await session.execute(statement)).scalar_one()
                except DBAPIError as exc:
                    # PG explicitly cancelled this atomic INSERT. A lost reply has no such guarantee.
                    if getattr(exc.orig, "sqlstate", None) in {"57014", "55P03"}:
                        raise AdmissionBusyError from exc
                    raise
                await session.commit()
        except IntegrityError as exc:
            if _is_admission_conflict(exc):
                raise RunConflictError(f"Run already exists or session has an active run: {run.session_id}") from None
            raise
        except (DBAPIError, TimeoutError, ConnectionError) as exc:
            if isinstance(exc, DBAPIError) and not (_is_db_timeout(exc) or exc.connection_invalidated):
                raise
            # A fresh connection can acknowledge the original admission. Never issue another INSERT.
            try:
                async with asyncio.timeout(self.ownership_config.io_timeout_seconds):
                    saved = await self.get(run.run_id)
            except Exception as read_error:
                raise AdmissionUnconfirmedError(run.run_id) from read_error
            if (saved is not None and saved.request_id == run.request_id and saved.session_id == run.session_id
                    and saved.owner_worker_id == self.worker_id and saved.lease_epoch == 1
                    and saved.status is RunStatus.PENDING and saved.finalized_at is None):
                return saved
            raise AdmissionUnconfirmedError(run.run_id) from exc
        # The row holds exactly what was sent, so the inputs are not read back.
        return replace(
            run, owner_worker_id=values["owner_worker_id"], lease_epoch=values["lease_epoch"],
            lease_expires_at=_utc_optional(lease_expires_at), finalized_at=values["finalized_at"],
            stream_state=values["stream_state"],
        )

    async def get(self, run_id: str) -> StoredRun | None:
        async with self._session_factory() as session:
            row = await session.get(RunRow, run_id)
            return None if row is None else _stored_from_row(row)

    async def get_lifecycle(self, run_id: str) -> tuple[RunStatus, bool] | None:
        async with self._session_factory() as session:
            row = (await session.execute(
                select(RunRow.status, RunRow.finalized_at).where(RunRow.run_id == run_id)
            )).one_or_none()
            return None if row is None else (RunStatus(row.status), row.finalized_at is not None)

    async def get_active_by_session(self, session_id: str) -> StoredRun | None:
        async with self._session_factory() as session:
            row = await session.scalar(
                select(RunRow)
                .where(RunRow.session_id == session_id, RunRow.finalized_at.is_(None))
                .order_by(RunRow.created_at.desc(), RunRow.run_id.desc())
                .limit(1)
            )
            return None if row is None else _stored_from_row(row)

    async def get_by_message_id(
        self, message_id: str, *, active_only: bool = False,
    ) -> StoredRun | None:
        async with self._session_factory() as session:
            statement = select(RunRow).where(RunRow.message_id == message_id)
            if active_only:
                statement = statement.where(
                    RunRow.status.in_([status.value for status in ACTIVE_RUN_STATUSES])
                )
            row = await session.scalar(
                statement.order_by(RunRow.created_at.desc(), RunRow.run_id.desc()).limit(1)
            )
            return None if row is None else _stored_from_row(row)

    async def mark_running(
        self, run_id: str, *, trace_id: str | None = None, lease_epoch: int | None = None
    ) -> StoredRun:
        return await self._owned_transition(run_id, lease_epoch, RunStatus.RUNNING, trace_id=trace_id)

    async def mark_terminal(
        self,
        run_id: str,
        *,
        status: RunStatus,
        output: Any = None,
        error: str | None = None,
        lease_epoch: int | None = None,
    ) -> StoredRun:
        if status not in TERMINAL_RUN_STATUSES:
            raise ValueError(f"Expected terminal status, got {status}")
        return await self._owned_transition(run_id, lease_epoch, status, output=output, error=error)

    async def transition_owned(
        self, run: StoredRun, status: RunStatus, *, trace_id: str | None = None,
        output: Any = None, error: str | None = None,
    ) -> StoredRun:
        return await self._owned_transition(
            run.run_id, run.lease_epoch, status, trace_id=trace_id, output=output, error=error, snapshot=run,
        )

    async def read_owned_state(self, run: StoredRun) -> StoredRun:
        async with self._session() as session:
            # A committed terminal write clears the lease but retains the owner's epoch.
            statement = select(*_OWNED_COLUMNS).where(*self._owned(run.run_id, run.lease_epoch, include_finalized=True))
            row = (await session.execute(statement)).one_or_none()
            if row is None:
                raise OwnershipLostError("Run ownership is no longer valid")
            return _stored_from_row(row, snapshot=run)

    async def _owned_transition(
        self, run_id: str, epoch: int | None, status: RunStatus, *,
        trace_id: str | None = None, output: Any = None, error: str | None = None,
        snapshot: StoredRun | None = None,
    ) -> StoredRun:
        if status is not RunStatus.RUNNING and status not in TERMINAL_RUN_STATUSES:
            raise ValueError(f"Expected a running or terminal status, got {status}")
        if epoch is None:
            raise OwnershipLostError("An explicit Run epoch is required")
        async with self._session() as session:
            conditions = self._owned(run_id, epoch)
            if status == RunStatus.RUNNING:
                statement = update(RunRow).where(
                    *conditions, RunRow.status == "pending", RunRow.cancel_requested_at.is_(None)
                ).values(status="running", trace_id=trace_id, updated_at=func.clock_timestamp(), stream_state="open")
            else:
                cancelled = RunRow.cancel_requested_at.is_not(None)
                expected_statuses = (
                    ["running"] if status == RunStatus.SUCCESS else [s.value for s in ACTIVE_RUN_STATUSES]
                )
                statement = update(RunRow).where(
                    *conditions, RunRow.status.in_(expected_statuses)
                ).values(
                    status=case((cancelled, "interrupted"), else_=status.value),
                    error=case((cancelled, "Run cancelled"), else_=error), updated_at=func.clock_timestamp(),
                    # Schema 001 uses 'ended' for normal finalization. Redis tracks event delivery.
                    finalized_at=func.clock_timestamp(), lease_expires_at=None, stream_state="ended",
                )
                # JSON requires SQLAlchemy's JSON bind processor, including for CASE.
                statement = statement.values(output_json=case(
                    (cancelled, literal(None, type_=JSON)), else_=literal(output, type_=JSON)
                ))
            columns = _OWNED_COLUMNS if snapshot is not None else RunRow.__table__.c
            row = (await session.execute(statement.returning(*columns))).one_or_none()
            if row is None:
                # A terminal retry reads the immutable winner, even if the first reply was lost.
                read_conditions = self._owned(run_id, epoch, include_finalized=status in TERMINAL_RUN_STATUSES)
                row = (await session.execute(select(*columns).where(*read_conditions))).one_or_none()
                if row is None:
                    raise OwnershipLostError("Run ownership is no longer valid")
                if status == RunStatus.RUNNING and row.status == "pending" and row.cancel_requested_at is not None:
                    raise RunCancelledError("Run cancellation was requested before start")
                if row.finalized_at is None:
                    raise RunConflictError("Run cannot transition from its current state")
            result = _stored_from_row(row, snapshot=snapshot)
            await session.commit()
            return result

    async def request_cancel(self, run_id: str) -> StoredRun:
        async with self._session_factory() as session:
            row = await session.scalar(update(RunRow).where(
                RunRow.run_id == run_id, RunRow.status.in_([s.value for s in ACTIVE_RUN_STATUSES])
            ).values(cancel_requested_at=func.coalesce(RunRow.cancel_requested_at, func.clock_timestamp()))
                .returning(RunRow))
            if row is None:
                row = await _require_row(session, run_id)
            result = _stored_from_row(row)
            await session.commit()
            return result

    async def renew(self, run: StoredRun) -> RunLease | None:
        async with self._session_factory() as session:
            row = (await session.execute(
                update(RunRow).where(*self._owned(run.run_id, run.lease_epoch))
                .values(lease_expires_at=self._lease(), updated_at=RunRow.updated_at)
                .returning(RunRow.lease_expires_at, RunRow.cancel_requested_at)
            )).one_or_none()
            if row is None:
                # Finalization may win while this independent heartbeat is in flight.
                finalized = await session.scalar(select(RunRow.finalized_at).where(
                    RunRow.run_id == run.run_id, RunRow.owner_worker_id == self.worker_id,
                    RunRow.lease_epoch == run.lease_epoch,
                ))
                if finalized is not None:
                    return None
                raise OwnershipLostError("Run ownership is no longer valid")
            result = RunLease(_as_utc(row.lease_expires_at), _utc_optional(row.cancel_requested_at))
            await session.commit()
            return result

    async def renew_many(self, runs: Sequence[StoredRun]) -> dict[str, RunLease | None]:
        """Renew every owned Run with one UPDATE per batch on one connection."""
        renewed: dict[str, RunLease | None] = {}
        if not runs:
            return renewed
        key = tuple_(RunRow.run_id, RunRow.lease_epoch)
        async with self._session() as session:
            for start in range(0, len(runs), _RENEW_BATCH_SIZE):
                pairs = [(run.run_id, run.lease_epoch) for run in runs[start:start + _RENEW_BATCH_SIZE]]
                rows = (await session.execute(
                    update(RunRow).where(
                        key.in_(pairs), RunRow.owner_worker_id == self.worker_id,
                        RunRow.finalized_at.is_(None), RunRow.lease_expires_at > func.clock_timestamp(),
                    )
                    .values(lease_expires_at=self._lease(), updated_at=RunRow.updated_at)
                    .returning(RunRow.run_id, RunRow.lease_expires_at, RunRow.cancel_requested_at)
                    .execution_options(synchronize_session=False)
                )).all()
                for row in rows:
                    renewed[row.run_id] = RunLease(
                        _as_utc(row.lease_expires_at), _utc_optional(row.cancel_requested_at),
                    )
                missing = [pair for pair in pairs if pair[0] not in renewed]
                if missing:
                    # Finalization may win while this independent heartbeat is in flight.
                    finalized = await session.execute(select(RunRow.run_id).where(
                        key.in_(missing), RunRow.owner_worker_id == self.worker_id,
                        RunRow.finalized_at.is_not(None),
                    ))
                    for (run_id,) in finalized:
                        renewed[run_id] = None
            await session.commit()
        return renewed

    def _recoverable(self):
        return (
            RunRow.finalized_at.is_(None),
            RunRow.status.in_([s.value for s in (*ACTIVE_RUN_STATUSES, *TERMINAL_RUN_STATUSES)]),
            RunRow.lease_expires_at <= func.clock_timestamp() - timedelta(seconds=self.ownership_config.grace_seconds),
        )

    async def expired_candidates(self, limit: int = 100) -> list[ExpiredRunCandidate]:
        async with self._session_factory() as session:
            query = select(RunRow.run_id, RunRow.lease_epoch).where(*self._recoverable())
            rows = await session.execute(query.order_by(RunRow.lease_expires_at, RunRow.run_id).limit(limit))
            return [ExpiredRunCandidate(run_id, epoch) for run_id, epoch in rows]

    async def claim_expired(self, run: ExpiredRunCandidate) -> StoredRun | None:
        async with self._session_factory() as session:
            active = RunRow.status.in_([s.value for s in ACTIVE_RUN_STATUSES])
            statement = update(RunRow).where(
                RunRow.run_id == run.run_id, RunRow.lease_epoch == run.lease_epoch,
                *self._recoverable(),
            )
            row = await session.scalar(statement.values(
                owner_worker_id=self.worker_id, lease_epoch=RunRow.lease_epoch + 1,
                finalized_at=func.clock_timestamp(), lease_expires_at=None, stream_state="closed_with_gap",
                status=case((active, "error"), else_=RunRow.status),
                error=case((active, "Gateway owner lost before finalization"), else_=RunRow.error),
                updated_at=case((active, func.clock_timestamp()), else_=RunRow.updated_at),
            ).returning(RunRow))
            result = None if row is None else _stored_from_row(row)
            await session.commit()
            return result


def _is_db_timeout(exc: DBAPIError) -> bool:
    return (getattr(exc.orig, "sqlstate", None) in {"57014", "55P03"}
            or isinstance(exc.orig, TimeoutError) or isinstance(exc.orig.__cause__, TimeoutError))


def _is_admission_conflict(exc: IntegrityError) -> bool:
    original = exc.orig
    # SQLAlchemy's asyncpg adapter wraps the native error with ``raise ... from``.
    # constraint_name lives on that native cause, not on the adapter's orig.
    cause = getattr(original, "__cause__", None)
    constraint = getattr(cause, "constraint_name", None)
    if getattr(original, "sqlstate", None) == "23505":
        return constraint in {"pk_runs", "uq_runs_session_unfinalized"}
    return False


async def _require_row(session: AsyncSession, run_id: str) -> RunRow:
    row = await session.get(RunRow, run_id)
    if row is None:
        raise RunNotFoundError(run_id)
    return row


def _values_from_stored(run: StoredRun) -> dict[str, Any]:
    return dict(
        owner_worker_id=run.owner_worker_id, lease_epoch=run.lease_epoch,
        lease_expires_at=run.lease_expires_at, cancel_requested_at=run.cancel_requested_at,
        finalized_at=run.finalized_at, stream_state=run.stream_state,
        run_id=run.run_id,
        session_id=run.session_id,
        request_id=run.request_id,
        agent_route=run.agent_route,
        status=run.status.value,
        on_disconnect=run.on_disconnect.value,
        platform_input_json=run.platform_input,
        business_input_json=run.business_input,
        output_json=run.output,
        trace_id=run.trace_id,
        message_id=run.message_id,
        error=run.error,
        created_at=run.created_at,
        updated_at=run.updated_at,
    )


def _stored_from_row(row: RunRow | Row, *, snapshot: StoredRun | None = None) -> StoredRun:
    return StoredRun(
        owner_worker_id=row.owner_worker_id, lease_epoch=row.lease_epoch,
        lease_expires_at=_utc_optional(row.lease_expires_at),
        cancel_requested_at=_utc_optional(row.cancel_requested_at),
        finalized_at=_utc_optional(row.finalized_at), stream_state=row.stream_state,
        run_id=row.run_id,
        session_id=row.session_id,
        request_id=row.request_id,
        agent_route=row.agent_route,
        platform_input=snapshot.platform_input if snapshot is not None else row.platform_input_json or {},
        business_input=snapshot.business_input if snapshot is not None else row.business_input_json or {},
        status=RunStatus(row.status),
        on_disconnect=DisconnectMode(row.on_disconnect),
        output=row.output_json,
        error=row.error,
        trace_id=row.trace_id,
        message_id=row.message_id,
        created_at=_as_utc(row.created_at),
        updated_at=_as_utc(row.updated_at),
    )


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _utc_optional(value: datetime | None) -> datetime | None:
    return None if value is None else _as_utc(value)
