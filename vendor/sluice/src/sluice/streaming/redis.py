from __future__ import annotations

import asyncio
import inspect
import json
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from redis.asyncio import BlockingConnectionPool, Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import ConnectionError as _RedisConnectionError
from redis.exceptions import TimeoutError as _RedisTimeoutError

from sluice.events import EventType, StableEvent
from sluice.streaming.base import (
    HEARTBEAT_SENTINEL,
    InvalidStreamCursor,
    StreamBridge,
    StreamEvent,
    StreamGap,
    StreamItem,
    StreamReplayUnavailable,
    SubscriptionReservation,
)

# Includes the pool's own "No connection available." timeout and failed connects.
_SUBSCRIPTION_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (_RedisConnectionError, _RedisTimeoutError)

_OWNERSHIP_SCRIPT = Path(__file__).with_name("ownership.lua").read_text(encoding="utf-8")

_KIND_EVENT = "event"
_KIND_END = "end"
_COUNT_FIELD = "published_event_count"
_STREAM_KEY_PREFIX = "sluice:stream_bridge"
_META_KEY_PREFIX = "sluice:stream_bridge_meta"
_REDIS_STREAM_ID_RE = re.compile(r"[0-9]+-[0-9]+")
_PUBLISHED_COUNT_RE = re.compile(r"0|[1-9][0-9]*")
_WRITER_EPOCH_RE = re.compile(r"[1-9][0-9]*")
_XREAD_COUNT = 64
_SOCKET_CONNECT_TIMEOUT_SECONDS = 5.0
_END_ENTRY = object()


class StreamCorruptionError(ValueError):
    """Redis retained data does not satisfy the stable stream contract."""


class RedisStreamBridge(StreamBridge):
    """A bounded, per-run Redis Streams transport for stable Gateway events."""

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        queue_maxsize: int = 2048,
        command_pool_max_connections: int = 128,
        command_pool_wait_seconds: float = 1.0,
        subscription_pool_max_connections: int = 512,
        subscription_pool_wait_seconds: float = 0.5,
        stream_ttl_seconds: int = 3600,
        client: Any | None = None,
    ) -> None:
        if queue_maxsize <= 0:
            raise ValueError("queue_maxsize must be greater than zero")
        if command_pool_max_connections <= 0 or subscription_pool_max_connections <= 0:
            raise ValueError("Redis connection pool limits must be greater than zero")
        if command_pool_wait_seconds <= 0 or subscription_pool_wait_seconds <= 0:
            raise ValueError("Redis connection pool wait budgets must be greater than zero")
        if stream_ttl_seconds < 0:
            raise ValueError("stream_ttl_seconds must be greater than or equal to zero")

        if client is None:
            if not redis_url:
                raise ValueError("redis_url is required when client is not provided")
            retry = Retry(NoBackoff(), 0)
            pool_options = {
                "decode_responses": True,
                "protocol": 2,
                "retry": retry,
                "retry_on_error": [],
                "socket_connect_timeout": _SOCKET_CONNECT_TIMEOUT_SECONDS,
                # XREAD owns the heartbeat deadline through its BLOCK value.
                # A client read timeout would fire first for long heartbeats.
                "socket_timeout": None,
            }
            # Writers and lease refreshes wait briefly for a connection instead of
            # failing fast; the wait stays inside the configured Run I/O budget.
            command_pool = BlockingConnectionPool.from_url(
                redis_url,
                max_connections=command_pool_max_connections,
                timeout=command_pool_wait_seconds,
                **pool_options,
            )
            # Every read made by an active subscriber uses this pool. A subscriber
            # holds one slot and issues one command at a time, so the slot count
            # below keeps this pool from ever being exhausted.
            subscription_pool = BlockingConnectionPool.from_url(
                redis_url,
                max_connections=subscription_pool_max_connections,
                timeout=subscription_pool_wait_seconds,
                **pool_options,
            )
            client = Redis.from_pool(command_pool)
            subscription_client = Redis.from_pool(subscription_pool)
            owns_client = True
        else:
            subscription_client = client
            owns_client = False

        self._redis = client
        self._subscription_redis = subscription_client
        self._ownership_script = self._redis.register_script(_OWNERSHIP_SCRIPT)
        self._buffer_size = queue_maxsize
        self._stream_ttl_seconds = stream_ttl_seconds
        self._owns_client = owns_client
        self._subscriber_limit = subscription_pool_max_connections
        self._subscribers = 0
        self._closed = False

    def reserve_subscription(self) -> SubscriptionReservation | None:
        # Synchronous check-and-increment: nothing can interleave on the event loop.
        if self._closed or self._subscribers >= self._subscriber_limit:
            return None
        self._subscribers += 1
        return SubscriptionReservation(self._release_subscriber)

    def _release_subscriber(self) -> None:
        self._subscribers -= 1

    async def check_health(self) -> None:
        self._raise_if_closed()
        if not await self._redis.ping():
            raise RuntimeError("Redis unavailable")

    async def _owned_operation(self, op, run_id, epoch, *args):
        self._raise_if_closed()
        result = await self._ownership_script(
            keys=[self._stream_key(run_id), self._meta_key(run_id)],
            args=[
                op,
                str(epoch),
                str(self._stream_ttl_seconds),
                str(self._buffer_size),
                *args,
            ],
        )
        if result == -1:
            raise RuntimeError("Redis writer fenced or stream evidence unavailable")
        return result

    async def initialize_owned(self, run_id: str, epoch: int) -> None:
        await self._owned_operation("initialize", run_id, epoch)

    async def publish_owned(self, run_id: str, event: StableEvent, epoch: int) -> None:
        data = json.dumps(event.data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        try:
            await self._owned_operation("publish", run_id, epoch, event.type.value, data)
        except (_RedisTimeoutError, _RedisConnectionError) as exc:
            raise TimeoutError("Redis publish acknowledgement unavailable") from exc

    async def end_owned(self, run_id: str, epoch: int, *, recover: bool = False) -> bool:
        result = await self._owned_operation("seal" if recover else "end", run_id, epoch)
        return bool(result)

    async def refresh_owned(self, run_id: str, epoch: int) -> None:
        await self._owned_operation("refresh", run_id, epoch)

    async def cleanup_owned(self, run_id: str, epoch: int, *, delay: float = 0) -> None:
        if delay:
            await asyncio.sleep(delay)
        if not self._closed:
            await self._owned_operation("cleanup", run_id, epoch)

    async def validate_owned_resume(self, run_id: str, last_event_id: str | None, *, pending: bool) -> EventType | None:
        self._raise_if_closed()
        if last_event_id is not None:
            parts = self._parse_stream_id(last_event_id)
            if parts is None or any(part > 2**64 - 1 for part in parts):
                raise InvalidStreamCursor
        stream_key = self._stream_key(run_id)
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hmget(self._meta_key(run_id), "writer_epoch", "closed", "gap", _COUNT_FIELD)
            pipe.xlen(stream_key)
            pipe.xrange(stream_key, count=1)
            pipe.xrevrange(stream_key, count=2)
            if last_event_id is not None:
                pipe.xrange(stream_key, min=last_event_id, max=last_event_id, count=1)
            result = await pipe.execute()
        epoch, closed, gap, count = result[0]
        length = self._parse_retained_length(result[1])
        if gap == "1":
            raise StreamReplayUnavailable
        if length == 0:
            pristine = epoch is not None and closed == "0" and gap == "0" and count == "0"
            absent = all(value is None for value in result[0]) and pending
            if not (pristine or absent):
                raise StreamReplayUnavailable
            if last_event_id is not None:
                raise InvalidStreamCursor
            return None
        published_count = self._parse_published_count(count)
        earliest_id, _, _ = self._validate_snapshot_metadata(
            published_count, length,
            self._require_sequence(result[2], "earliest entries"),
            self._require_sequence(result[3], "latest entries"),
        )
        if earliest_id is None or published_count == 0:
            raise StreamReplayUnavailable
        if last_event_id is None:
            if published_count is not None and published_count > self._buffer_size:
                raise StreamReplayUnavailable
        elif self._stream_id_lt(last_event_id, earliest_id):
            raise StreamReplayUnavailable
        else:
            entries = self._require_sequence(result[4], "cursor entry")
            if not entries:
                raise InvalidStreamCursor
            event_id, fields = self._single_entry(entries, "cursor")
            entry = self._entry_from_redis(event_id, fields)
            if event_id != last_event_id or not isinstance(entry, StreamEvent):
                raise InvalidStreamCursor
            return entry.event.type
        return None

    @staticmethod
    def _stream_key(run_id: str) -> str:
        return f"{_STREAM_KEY_PREFIX}:{{{run_id}}}"

    @staticmethod
    def _meta_key(run_id: str) -> str:
        return f"{_META_KEY_PREFIX}:{{{run_id}}}"

    def subscribe(
        self,
        run_id: str,
        *,
        last_event_id: str | None = None,
        heartbeat_interval: float = 15.0,
        reservation: SubscriptionReservation | None = None,
    ) -> AsyncIterator[StreamItem]:
        return self._subscribe(
            run_id,
            last_event_id=last_event_id,
            heartbeat_interval=heartbeat_interval,
            reservation=reservation,
        )

    async def _subscribe(
        self,
        run_id: str,
        *,
        last_event_id: str | None,
        heartbeat_interval: float,
        reservation: SubscriptionReservation | None,
    ) -> AsyncIterator[StreamItem]:
        self._raise_if_closed()
        if reservation is None or not reservation.claim():
            reservation = self.reserve_subscription()
            if reservation is None or not reservation.claim():
                # No subscriber slot: end with a gap so the client falls back to the
                # durable Run result. Callers normally reserve before admission.
                yield self._unavailable_gap(last_event_id)
                return
        # Every subscriber holds one slot and issues one command at a time, and the
        # subscription pool has as many connections as there are slots, so this
        # pool is not expected to run dry. Transport failures still end the
        # subscription with a gap rather than an aborted response.
        try:
            async for item in self._subscribe_open(
                run_id,
                last_event_id=last_event_id,
                heartbeat_interval=heartbeat_interval,
            ):
                yield item
        except _SUBSCRIPTION_TRANSPORT_ERRORS:
            if self._closed:
                return
            yield self._unavailable_gap(last_event_id)
        except Exception:
            if self._closed:
                return
            raise
        finally:
            reservation.release()

    @staticmethod
    def _unavailable_gap(last_event_id: str | None) -> StreamGap:
        origin = last_event_id or "0-0"
        return StreamGap(
            requested_event_id=last_event_id,
            earliest_available_event_id=origin,
            latest_available_event_id=origin,
        )

    async def _subscribe_open(
        self,
        run_id: str,
        *,
        last_event_id: str | None,
        heartbeat_interval: float,
    ) -> AsyncIterator[StreamItem]:
        self._raise_if_closed()
        stream_key = self._stream_key(run_id)
        meta_key = self._meta_key(run_id)

        origin_check_pending = last_event_id is None
        gap_detection_enabled = last_event_id is not None and self._parse_stream_id(last_event_id) is not None
        if last_event_id is None:
            stream_id = "0-0"
        elif gap_detection_enabled:
            stream_id = last_event_id
        else:
            stream_id = await self._resolve_malformed_cursor(stream_key)

        block_ms = max(1, int(heartbeat_interval * 1000)) if heartbeat_interval > 0 else 1
        live_batch_limit = min(_XREAD_COUNT, self._buffer_size)
        pending_initial_response: Sequence[Any] | None = None

        while True:
            if self._closed:
                return
            snapshot_stream_id = stream_id
            pending_initial_tail_id: str | None = None
            if pending_initial_response is not None:
                pending_initial_tail_id = self._response_tail_id(pending_initial_response)
                if pending_initial_tail_id is None:
                    pending_initial_response = None
                else:
                    snapshot_stream_id = pending_initial_tail_id

            # Capture before the read: the first publish can finish while this
            # snapshot is in flight, even when the snapshot itself is still empty.
            snapshot = await self._read_snapshot(meta_key, stream_key, snapshot_stream_id)
            published_count, retained_length, earliest_entries, latest_entries, response, owned_empty = snapshot
            earliest_id, tail_id, gap_latest_id = self._validate_snapshot_metadata(
                published_count,
                retained_length,
                earliest_entries,
                latest_entries,
                allow_owned_empty=owned_empty,
            )
            if origin_check_pending and published_count is not None and published_count > self._buffer_size:
                if earliest_id is None or gap_latest_id is None:
                    raise StreamCorruptionError("Redis stream origin metadata has no retained bounds")
                yield StreamGap(
                    requested_event_id=None,
                    earliest_available_event_id=earliest_id,
                    latest_available_event_id=gap_latest_id,
                )
                return

            if earliest_id is not None and (gap_detection_enabled or pending_initial_tail_id is not None):
                if self._stream_id_lt(snapshot_stream_id, earliest_id):
                    if gap_latest_id is None:
                        raise StreamCorruptionError("Redis stream has an earliest entry without a latest entry")
                    yield StreamGap(
                        requested_event_id=None if pending_initial_tail_id is not None else stream_id,
                        earliest_available_event_id=earliest_id,
                        latest_available_event_id=gap_latest_id,
                    )
                    return

            responses_to_process: list[Sequence[Any]] = []
            if pending_initial_response is not None:
                responses_to_process.append(pending_initial_response)
                pending_initial_response = None
            if response:
                responses_to_process.append(response)

            if responses_to_process:
                if origin_check_pending:
                    origin_check_pending = False
                for retained_response in responses_to_process:
                    for event_id, fields in self._response_entries(retained_response):
                        stream_id = event_id
                        gap_detection_enabled = True
                        entry = self._entry_from_redis(event_id, fields)
                        if entry is _END_ENTRY:
                            return
                        yield entry
                continue

            if tail_id is not None and not self._stream_id_lt(stream_id, tail_id):
                latest_entry = self._latest_entry(latest_entries)
                if self._entry_from_redis(*latest_entry) is _END_ENTRY:
                    return

            # Tail the stream with one blocking read per batch. Anything a single
            # read cannot prove complete goes back to the snapshot above.
            while True:
                if self._closed:
                    return
                wake_response = await self._subscription_redis.xread(
                    {stream_key: stream_id},
                    count=_XREAD_COUNT,
                    block=block_ms,
                )
                if self._closed:
                    return
                if not wake_response:
                    yield HEARTBEAT_SENTINEL
                    break
                live_events = self._live_events(wake_response, live_batch_limit)
                if live_events is None:
                    # A no-cursor subscriber that proved the stream empty has not yet
                    # established a retained baseline. Keep its first wake provisional
                    # until the next atomic snapshot validates count and watermarks.
                    if origin_check_pending and earliest_id is None:
                        pending_initial_response = wake_response
                    break
                origin_check_pending = False
                gap_detection_enabled = True
                for event in live_events:
                    stream_id = event.id
                    yield event

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._owns_client:
            await self._close_client(self._redis)
            if self._subscription_redis is not self._redis:
                await self._close_client(self._subscription_redis)

    @staticmethod
    async def _close_client(client: Any) -> None:
        close = getattr(client, "aclose", None) or getattr(client, "close", None)
        if close is not None:
            result = close()
            if inspect.isawaitable(result):
                await result

    async def _resolve_malformed_cursor(self, stream_key: str) -> str:
        entries = await self._subscription_redis.xrevrange(stream_key, count=1)
        if not entries:
            return "0-0"
        event_id, fields = self._single_entry(entries, "tail")
        if self._entry_from_redis(event_id, fields) is _END_ENTRY:
            return "0-0"
        return event_id

    async def _read_snapshot(
        self,
        meta_key: str,
        stream_key: str,
        stream_id: str,
    ) -> tuple[int | None, int, Sequence[Any], Sequence[Any], Sequence[Any], bool]:
        async with self._subscription_redis.pipeline(transaction=True) as pipe:
            pipe.hget(meta_key, _COUNT_FIELD)
            pipe.xlen(stream_key)
            pipe.xrange(stream_key, count=1)
            # Two entries keep an internal END marker out of StreamGap.latest.
            pipe.xrevrange(stream_key, count=2)
            pipe.xread({stream_key: stream_id}, count=_XREAD_COUNT)
            pipe.hget(meta_key, "writer_epoch")
            pipe.hget(meta_key, "closed")
            pipe.hget(meta_key, "gap")
            result = await pipe.execute()

        if not isinstance(result, Sequence) or isinstance(result, (str, bytes)) or len(result) != 8:
            raise StreamCorruptionError("Redis stream snapshot has an invalid response shape")
        published_count, retained_length, earliest_entries, latest_entries, response, epoch, closed, gap = result
        if gap == "1":
            raise StreamReplayUnavailable
        owned_empty = (
            isinstance(epoch, str) and _WRITER_EPOCH_RE.fullmatch(epoch) is not None and closed == "0" and gap == "0"
        )
        return (
            self._parse_published_count(published_count),
            self._parse_retained_length(retained_length),
            self._require_sequence(earliest_entries, "earliest entries"),
            self._require_sequence(latest_entries, "latest entries"),
            self._require_sequence(response, "stream response"),
            owned_empty,
        )

    def _validate_snapshot_metadata(
        self,
        published_count: int | None,
        retained_length: int,
        earliest_entries: Sequence[Any],
        latest_entries: Sequence[Any],
        *, allow_owned_empty: bool = False,
    ) -> tuple[str | None, str | None, str | None]:
        if not earliest_entries and not latest_entries:
            if retained_length != 0:
                raise StreamCorruptionError("Redis stream length has no retained bounds")
            # Ownership metadata is committed before the first event. An atomic
            # snapshot must distinguish that valid window from lost event data.
            if published_count is not None and not (allow_owned_empty and published_count == 0):
                raise StreamCorruptionError("Redis stream metadata exists without retained entries")
            return None, None, None
        if not earliest_entries or not latest_entries:
            raise StreamCorruptionError("Redis stream snapshot has inconsistent retained bounds")
        if published_count is None:
            raise StreamCorruptionError("Redis stream is missing published_event_count")

        earliest_entry = self._single_entry(earliest_entries, "earliest")
        self._entry_from_redis(*earliest_entry)
        latest = self._normalise_entries(latest_entries, "latest")
        if len(latest) > 2:
            raise StreamCorruptionError("Redis latest response contains too many entries")

        tail_entry = latest[0]
        tail_decoded = self._entry_from_redis(*tail_entry)
        gap_latest_id = tail_entry[0]
        if tail_decoded is _END_ENTRY and len(latest) == 2:
            preceding_entry = latest[1]
            if self._entry_from_redis(*preceding_entry) is not _END_ENTRY:
                gap_latest_id = preceding_entry[0]

        expected_length = min(published_count, self._buffer_size)
        if tail_decoded is _END_ENTRY:
            expected_length += 1
        if retained_length != expected_length:
            raise StreamCorruptionError("Redis stream length disagrees with published_event_count")
        return earliest_entry[0], tail_entry[0], gap_latest_id

    @classmethod
    def _entry_from_redis(cls, event_id: Any, fields: Any) -> StreamEvent | object:
        normalised_event_id = cls._decode_text(event_id, "event id")
        if cls._parse_stream_id(normalised_event_id) is None:
            raise StreamCorruptionError("Redis stream entry has an invalid event id")
        if not isinstance(fields, Mapping):
            raise StreamCorruptionError("Redis stream entry fields are not a mapping")
        payload = {
            cls._decode_text(key, "field name"): cls._decode_text(value, "field value")
            for key, value in fields.items()
        }

        kind = payload.get("kind")
        if kind == _KIND_END:
            return _END_ENTRY
        if kind != _KIND_EVENT:
            raise StreamCorruptionError("Redis stream entry has a missing or unknown kind")
        if "event" not in payload or "data" not in payload:
            raise StreamCorruptionError("Redis event entry is missing required fields")

        try:
            event_type = EventType(payload["event"])
        except ValueError:
            raise StreamCorruptionError("Redis event entry has an unknown event type") from None
        try:
            data = json.loads(payload["data"], parse_constant=cls._reject_json_constant)
        except (json.JSONDecodeError, ValueError):
            raise StreamCorruptionError("Redis event entry contains invalid JSON") from None
        if not isinstance(data, dict):
            raise StreamCorruptionError("Redis event entry data is not an object")
        try:
            event = StableEvent(event_type, data)
        except (TypeError, ValueError):
            raise StreamCorruptionError("Redis event entry violates the StableEvent contract") from None
        return StreamEvent(id=normalised_event_id, event=event)

    @classmethod
    def _response_entries(cls, response: Sequence[Any]) -> list[tuple[str, Mapping[Any, Any]]]:
        entries_out: list[tuple[str, Mapping[Any, Any]]] = []
        for stream_result in response:
            if not cls._is_pair(stream_result):
                raise StreamCorruptionError("Redis XREAD response has an invalid stream item")
            _stream_name, entries = stream_result
            entries = cls._require_sequence(entries, "XREAD entries")
            entries_out.extend(cls._checked_entry(entry, "XREAD") for entry in entries)
        return entries_out

    @classmethod
    def _live_events(cls, response: Sequence[Any], limit: int) -> list[StreamEvent] | None:
        """Decode a blocking read that provably continues right after its cursor.

        The writer trims with an exact MAXLEN. Once a cursor has been trimmed
        away, at least a full buffer of newer entries exists, so a read from it
        returns a full batch. A batch below ``limit`` (the smaller of the read
        count and the buffer size) therefore skipped nothing.

        Returns None for a full batch, and for one that holds the end marker:
        the stream is validated as a whole before a subscriber ends cleanly.
        """

        entries = cls._response_entries(response)
        if not entries or len(entries) >= limit:
            return None
        events: list[StreamEvent] = []
        for event_id, fields in entries:
            entry = cls._entry_from_redis(event_id, fields)
            if not isinstance(entry, StreamEvent):
                return None
            events.append(entry)
        return events

    @classmethod
    def _response_tail_id(cls, response: Sequence[Any]) -> str | None:
        entries = cls._response_entries(response)
        return entries[-1][0] if entries else None

    @classmethod
    def _latest_entry(cls, entries: Sequence[Any]) -> tuple[str, Mapping[Any, Any]]:
        normalised = cls._normalise_entries(entries, "latest")
        if len(normalised) > 2:
            raise StreamCorruptionError("Redis latest response contains too many entries")
        return normalised[0]

    @classmethod
    def _normalise_entries(
        cls,
        entries: Sequence[Any],
        label: str,
    ) -> list[tuple[str, Mapping[Any, Any]]]:
        if not entries:
            raise StreamCorruptionError(f"Redis {label} response does not contain an entry")
        return [cls._checked_entry(entry, label) for entry in entries]

    @classmethod
    def _single_entry(cls, entries: Sequence[Any], label: str) -> tuple[str, Mapping[Any, Any]]:
        if len(entries) != 1:
            raise StreamCorruptionError(f"Redis {label} response does not contain exactly one entry")
        return cls._checked_entry(entries[0], label)

    @classmethod
    def _checked_entry(cls, entry: Any, label: str) -> tuple[str, Mapping[Any, Any]]:
        """Validate the shape of one ``(id, fields)`` entry and decode its id."""

        if not cls._is_pair(entry):
            raise StreamCorruptionError(f"Redis {label} entry has an invalid shape")
        event_id, fields = entry
        if not isinstance(fields, Mapping):
            raise StreamCorruptionError(f"Redis {label} entry fields are not a mapping")
        normalised_event_id = cls._decode_text(event_id, "event id")
        if cls._parse_stream_id(normalised_event_id) is None:
            raise StreamCorruptionError(f"Redis {label} entry has an invalid event id")
        return normalised_event_id, fields

    @staticmethod
    def _is_pair(value: Any) -> bool:
        return isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) == 2

    @staticmethod
    def _require_sequence(value: Any, label: str) -> Sequence[Any]:
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
            raise StreamCorruptionError(f"Redis {label} has an invalid response shape")
        return value

    @staticmethod
    def _decode_text(value: Any, label: str) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, bytes):
            try:
                return value.decode("utf-8")
            except UnicodeDecodeError:
                raise StreamCorruptionError(f"Redis {label} is not valid UTF-8") from None
        raise StreamCorruptionError(f"Redis {label} is not text")

    @classmethod
    def _parse_published_count(cls, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise StreamCorruptionError("Redis published_event_count is invalid")
        if isinstance(value, int):
            count = value
        else:
            raw = cls._decode_text(value, _COUNT_FIELD)
            if _PUBLISHED_COUNT_RE.fullmatch(raw) is None:
                raise StreamCorruptionError("Redis published_event_count is invalid")
            count = int(raw)
        if count < 0:
            raise StreamCorruptionError("Redis published_event_count is negative")
        return count

    @staticmethod
    def _parse_retained_length(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise StreamCorruptionError("Redis stream length is invalid")
        return value

    @staticmethod
    def _reject_json_constant(value: str) -> None:
        raise ValueError(f"invalid JSON constant: {value}")

    @staticmethod
    def _parse_stream_id(event_id: str) -> tuple[int, int] | None:
        if _REDIS_STREAM_ID_RE.fullmatch(event_id) is None:
            return None
        milliseconds, separator, sequence = event_id.partition("-")
        return int(milliseconds), int(sequence) if separator else 0

    @classmethod
    def _stream_id_lt(cls, left: str, right: str) -> bool:
        left_parts = cls._parse_stream_id(left)
        right_parts = cls._parse_stream_id(right)
        if left_parts is None or right_parts is None:
            raise StreamCorruptionError("Redis stream comparison received an invalid event id")
        return left_parts < right_parts

    def _raise_if_closed(self) -> None:
        if self._closed:
            raise RuntimeError("StreamBridge is closed")
