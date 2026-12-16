from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sluice.config.deployment import RunOwnershipConfig
from sluice.runs.schemas import DisconnectMode, RunStatus


class RunConflictError(RuntimeError):
    pass


class RunCancelledError(RunConflictError):
    """A durable cancellation request prevented a pending Run from starting."""


class OwnershipLostError(RuntimeError):
    pass


class RunRecoveryRequired(OwnershipLostError):
    """Local execution has stopped because the last write could not be confirmed."""


class AdmissionBusyError(RuntimeError):
    """A timeout prevented the Run from being inserted."""


class AdmissionUnconfirmedError(RuntimeError):
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        super().__init__("Run admission could not be confirmed")


class RunNotFoundError(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class RunLease:
    """Renewal returns only coordination data, never a stale Run/output snapshot."""

    expires_at: datetime
    cancel_requested_at: datetime | None


@dataclass(frozen=True, slots=True)
class ExpiredRunCandidate:
    run_id: str
    lease_epoch: int


@dataclass(frozen=True, slots=True)
class StoredRun:
    run_id: str
    session_id: str
    request_id: str
    agent_route: str
    platform_input: dict[str, Any] = field(default_factory=dict)
    business_input: dict[str, Any] = field(default_factory=dict)
    status: RunStatus = RunStatus.PENDING
    on_disconnect: DisconnectMode = DisconnectMode.CONTINUE
    output: Any = None
    error: str | None = None
    trace_id: str | None = None
    message_id: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    owner_worker_id: str | None = None
    lease_epoch: int = 0
    lease_expires_at: datetime | None = None
    cancel_requested_at: datetime | None = None
    finalized_at: datetime | None = None
    stream_state: str = "uninitialized"


class RunStore(ABC):
    ownership_config: RunOwnershipConfig

    @abstractmethod
    async def create(self, run: StoredRun) -> StoredRun: ...

    @abstractmethod
    async def get(self, run_id: str) -> StoredRun | None: ...

    async def get_lifecycle(self, run_id: str) -> tuple[RunStatus, bool] | None:
        run = await self.get(run_id)
        return None if run is None else (run.status, run.finalized_at is not None)

    @abstractmethod
    async def get_active_by_session(self, session_id: str) -> StoredRun | None: ...

    @abstractmethod
    async def get_by_message_id(
        self, message_id: str, *, active_only: bool = False,
    ) -> StoredRun | None: ...

    @abstractmethod
    async def mark_running(
        self, run_id: str, *, trace_id: str | None = None, lease_epoch: int | None = None
    ) -> StoredRun: ...

    @abstractmethod
    async def mark_terminal(
        self,
        run_id: str,
        *,
        status: RunStatus,
        output: Any = None,
        error: str | None = None,
        lease_epoch: int | None = None,
    ) -> StoredRun: ...

    async def transition_owned(
        self, run: StoredRun, status: RunStatus, *, trace_id: str | None = None,
        output: Any = None, error: str | None = None,
    ) -> StoredRun:
        """Transition using an admitted snapshot. Stores may reuse its immutable inputs."""
        if status is RunStatus.RUNNING:
            return await self.mark_running(run.run_id, trace_id=trace_id, lease_epoch=run.lease_epoch)
        return await self.mark_terminal(
            run.run_id, status=status, output=output, error=error, lease_epoch=run.lease_epoch,
        )

    async def read_owned_state(self, run: StoredRun) -> StoredRun:
        """Confirm writes made under the same owner and epoch."""
        raise OwnershipLostError("This store cannot confirm the durable Run state")

    async def request_cancel(self, run_id: str) -> StoredRun:
        raise NotImplementedError("This store does not implement durable cancellation")

    async def renew(self, run: StoredRun) -> RunLease | None:
        """Return the renewed lease, or None if this owner already finalized it."""
        raise NotImplementedError("This store does not implement Run ownership")

    async def renew_many(self, runs: Sequence[StoredRun]) -> dict[str, RunLease | None]:
        """Renew several owned Runs at once.

        A Run maps to its renewed lease, or to None if this owner already
        finalized it. A Run missing from the result is no longer owned.
        """
        renewed: dict[str, RunLease | None] = {}
        for run in runs:
            try:
                renewed[run.run_id] = await self.renew(run)
            except OwnershipLostError:
                pass
        return renewed

    async def expired_candidates(self, limit: int = 100) -> list[ExpiredRunCandidate]:
        raise NotImplementedError("This store does not implement lease recovery")

    async def claim_expired(self, run: ExpiredRunCandidate) -> StoredRun | None:
        raise NotImplementedError("This store does not implement lease recovery")
