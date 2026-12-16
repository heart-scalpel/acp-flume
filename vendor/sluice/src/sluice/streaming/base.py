import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

from sluice.events import EventType, StableEvent


class InvalidStreamCursor(ValueError):
    """The cursor was not issued by this Run's stream."""


class StreamReplayUnavailable(RuntimeError):
    """The retained buffer cannot provide a complete replay."""


@dataclass(frozen=True, slots=True)
class StreamEvent:
    id: str
    event: StableEvent


@dataclass(frozen=True, slots=True)
class StreamGap:
    requested_event_id: str | None
    earliest_available_event_id: str
    latest_available_event_id: str


@dataclass(frozen=True, slots=True)
class BridgeHeartbeat:
    pass


HEARTBEAT_SENTINEL = BridgeHeartbeat()
StreamItem = StreamEvent | StreamGap | BridgeHeartbeat


class SubscriptionReservation:
    """One stream subscriber slot, reserved before a Run is admitted.

    The HTTP handler reserves the slot, and the subscriber claims it when the
    response body starts. HTTP requests release the slot on exit even when
    the body never starts. Release is idempotent.
    """

    __slots__ = ("_on_release", "_released", "_expiry")

    def __init__(
        self, on_release: Callable[[], None] | None = None, *, claim_within: float | None = None,
    ) -> None:
        self._on_release = on_release
        self._released = False
        self._expiry: asyncio.TimerHandle | None = None
        if claim_within is not None:
            self._expiry = asyncio.get_running_loop().call_later(claim_within, self.release)

    @property
    def released(self) -> bool:
        return self._released

    def claim(self) -> bool:
        """Take ownership for the lifetime of a subscriber; False if already released."""
        if self._released:
            return False
        self._cancel_expiry()
        return True

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._cancel_expiry()
        if self._on_release is not None:
            self._on_release()

    def _cancel_expiry(self) -> None:
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None


class StreamBridge(ABC):
    async def check_health(self) -> None:
        return None

    def reserve_subscription(self) -> SubscriptionReservation | None:
        """Reserve a subscriber slot without waiting; None when capacity is exhausted."""
        return SubscriptionReservation()

    @abstractmethod
    async def initialize_owned(self, run_id: str, epoch: int) -> None: ...

    @abstractmethod
    async def publish_owned(self, run_id: str, event: StableEvent, epoch: int) -> None: ...

    @abstractmethod
    async def end_owned(self, run_id: str, epoch: int, *, recover: bool = False) -> bool: ...

    @abstractmethod
    async def refresh_owned(self, run_id: str, epoch: int) -> None: ...

    @abstractmethod
    async def cleanup_owned(self, run_id: str, epoch: int, *, delay: float = 0) -> None: ...

    @abstractmethod
    async def validate_owned_resume(
        self, run_id: str, last_event_id: str | None, *, pending: bool
    ) -> EventType | None:
        """Validate a replay and return the type of the accepted event at the cursor."""
        ...

    @abstractmethod
    def subscribe(
        self,
        run_id: str,
        *,
        last_event_id: str | None = None,
        heartbeat_interval: float = 15.0,
        reservation: SubscriptionReservation | None = None,
    ) -> AsyncIterator[StreamItem]: ...

    @abstractmethod
    async def close(self) -> None: ...
