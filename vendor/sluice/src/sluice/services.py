import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import aclosing

from fastapi import Request, status

from sluice.agent_protocol import AgentFactoryResolutionError, RuntimeBundle, resolve_agent_factory
from sluice.config import RunConfigResolutionError, RunConfigResolver
from sluice.core.errors import GatewayError
from sluice.core.ids import resolve_session_id
from sluice.core.tracing import TraceContext
from sluice.deps import (
    acquire_runtime,
    get_agent_concurrency,
    get_app_config,
    get_run_manager,
    get_stream_bridge,
)
from sluice.events import EventType
from sluice.platform_context import (
    resolve_platform_message_id,
    resolve_platform_user_id,
    resolve_platform_zone_id,
)
from sluice.platform_sse import PlatformSseContext, encode_platform_sse, encode_stream_gap
from sluice.runs import TERMINAL_RUN_STATUSES, DisconnectMode, RunRecord, RunStatus
from sluice.runs.store import RunConflictError, RunNotFoundError, StoredRun
from sluice.runs.store.base import AdmissionBusyError, AdmissionUnconfirmedError
from sluice.runs.supervisor import supervise_run
from sluice.schemas.runs import PlatformRunRequest
from sluice.streaming import (
    HEARTBEAT_SENTINEL,
    InvalidStreamCursor,
    StreamGap,
    StreamReplayUnavailable,
    SubscriptionReservation,
)

logger = logging.getLogger(__name__)
RUN_TASK_ATTACHMENT_FAILED_ERROR = "Failed to attach the run task"
_WAIT_POLL_INITIAL_SECONDS = 0.2
_WAIT_POLL_MAX_SECONDS = 2.0
# A heartbeat check is advisory; a slow store must not delay the keep-alive frame.
_HEARTBEAT_CHECK_TIMEOUT_SECONDS = 3.0
_TERMINAL_EVENTS = frozenset({EventType.AGENT_FINISHED, EventType.RUN_FAILED, EventType.RUN_INTERRUPTED})


def reserve_stream_or_503(request: Request) -> SubscriptionReservation:
    """Reserve this request's stream subscriber slot before any Run is admitted.

    The slot is held from here until the subscriber ends, so a Run is never
    admitted for a caller whose own stream could not be observed.
    """

    reservation = get_stream_bridge(request).reserve_subscription()
    if reservation is None:
        raise GatewayError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "GATEWAY_BUSY",
            "Gateway stream capacity reached",
        )
    return reservation


async def start_run(
    request: Request,
    body: PlatformRunRequest,
    *,
    agent_route: str,
    request_id: str,
    trace_context: TraceContext,
) -> RunRecord:
    """Resolve, durably admit, and attach one main-platform Run."""

    # Acquire the generation before reading configuration so route admission,
    # factory selection and telemetry all use one immutable snapshot.
    runtime_lease = await acquire_runtime(request)
    app_config = runtime_lease.app_config
    agent_config = app_config.get_agent_by_route(agent_route)
    if agent_config is None or not agent_config.enabled:
        await runtime_lease.release()
        raise GatewayError(status.HTTP_404_NOT_FOUND, "AGENT_ROUTE_NOT_FOUND", "Agent route not found")

    try:
        effective_config = RunConfigResolver.resolve(
            app_config,
            requested_agent_name=agent_config.name,
        )
    except RunConfigResolutionError as exc:
        await runtime_lease.release()
        raise GatewayError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "AGENT_CONFIG_INVALID", str(exc)
        ) from exc
    try:
        agent_factory = resolve_agent_factory(
            effective_config.agent.name,
            RuntimeBundle(runtime_lease.factories, runtime_lease.event_recorder),
        )
    except AgentFactoryResolutionError as exc:
        await runtime_lease.release()
        raise GatewayError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "AGENT_CONFIG_INVALID", str(exc)
        ) from exc

    manager = get_run_manager(request)
    stream_bridge = get_stream_bridge(request)
    user_id = resolve_platform_user_id(body.platform_input)
    zone_id = resolve_platform_zone_id(body.platform_input)
    session_id = resolve_session_id(body.session_id)
    concurrency = get_agent_concurrency(request)
    concurrency_limit = effective_config.agent.max_concurrency
    concurrency_token = concurrency.try_acquire(effective_config.agent.name, concurrency_limit)
    if concurrency_limit is not None and concurrency_token is None:
        await runtime_lease.release()
        raise GatewayError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "AGENT_BUSY",
            "Agent concurrency limit reached",
        )

    # Until the supervisor task owns the slot, every exit path (including
    # cancellation of this request) must release it.
    handed_off = False
    try:
        try:
            record = await manager.create(
                session_id=session_id,
                request_id=request_id,
                trace_id=trace_context.trace_id,
                message_id=body.message_id,
                agent_route=agent_route,
                platform_input=body.platform_input,
                business_input=body.business_input,
                on_disconnect=DisconnectMode.CONTINUE,
            )
        except AdmissionBusyError:
            raise GatewayError(503, "GATEWAY_BUSY", "Run admission timed out before the Run was created") from None
        except AdmissionUnconfirmedError as exc:
            result_url = f"/api/sessions/{session_id}/runs/{exc.run_id}"
            raise GatewayError(
                503, "RUN_ADMISSION_UNCONFIRMED", str(exc), run_id=exc.run_id,
                headers={"Content-Location": result_url}, result_url=result_url,
            ) from exc
        except RunConflictError as exc:
            concurrency.release(concurrency_token)
            headers = {}
            active_run_id = None
            active_run = await manager.get_active_by_session(session_id)
            if active_run is not None and active_run.finalized_at is None:
                active_run_id = active_run.run_id
                headers["X-Active-Run-Id"] = active_run.run_id
                headers["X-Active-Run-Stream"] = f"/api/runs/{active_run.run_id}/stream"
            raise GatewayError(
                status.HTTP_409_CONFLICT,
                "SESSION_BUSY",
                str(exc),
                headers=headers,
                run_id=active_run_id,
            ) from exc
        except RuntimeError:
            raise GatewayError(
                status.HTTP_503_SERVICE_UNAVAILABLE, "GATEWAY_UNAVAILABLE", "Gateway cannot admit a Run"
            ) from None

        supervisor = supervise_run(
            record,
            manager=manager,
            effective_config=effective_config,
            trace_context=trace_context,
            user_id=user_id,
            zone_id=zone_id,
            stream_bridge=stream_bridge,
            agent_factory=agent_factory,
            event_recorder=runtime_lease.event_recorder,
            runtime_lease=runtime_lease,
            delta_coalesce_ms=app_config.stream_bridge.delta_coalesce_ms,
        )
        record.runtime_lease = runtime_lease
        try:
            # Preserve invariant: no await between admission and task attachment.
            task = manager.attach_task(record, supervisor)
        except Exception as exc:
            supervisor.close()
            logger.error(
                "Failed to attach run task %s (%s)",
                record.run_id,
                type(exc).__name__,
            )
            concurrency.release(concurrency_token)
            await manager.finish(
                record,
                status=RunStatus.ERROR,
                error=RUN_TASK_ATTACHMENT_FAILED_ERROR,
            )
            try:
                await manager.close_owned_stream(record, stream_bridge, recover=True)
            except Exception:
                pass  # Its durable lease lets the periodic reaper finish this Run.
            raise GatewayError(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                "RUN_START_FAILED",
                RUN_TASK_ATTACHMENT_FAILED_ERROR,
                run_id=record.run_id,
            ) from exc
        # The callback runs however the task ends, including cancellation before it starts.
        task.add_done_callback(lambda _task: concurrency.release(concurrency_token))
        handed_off = True
        return record
    finally:
        if not handed_off:
            concurrency.release(concurrency_token)
            await runtime_lease.release()


async def get_run_or_404(
    request: Request,
    run_id: str,
    *,
    session_id: str | None = None,
) -> StoredRun:
    run = await get_run_manager(request).get(run_id)
    if run is None or (session_id is not None and run.session_id != session_id):
        raise GatewayError(status.HTTP_404_NOT_FOUND, "RUN_NOT_FOUND", "Run not found")
    return run


async def cancel_run_or_404(request: Request, run_id: str) -> StoredRun:
    try:
        return await get_run_manager(request).request_cancel(run_id)
    except RunNotFoundError as exc:
        raise GatewayError(status.HTTP_404_NOT_FOUND, "RUN_NOT_FOUND", "Run not found") from exc


async def cancel_run_by_message_or_404(request: Request, message_id: str) -> StoredRun:
    """Cancel the Run associated with a platform message without exposing its Run ID."""

    normalized_message_id = resolve_platform_message_id({"message_id": message_id})
    if normalized_message_id is None:
        raise GatewayError(status.HTTP_404_NOT_FOUND, "RUN_NOT_FOUND", "Run not found")

    manager = get_run_manager(request)
    run = await manager.get_by_message_id(normalized_message_id, active_only=True)
    if run is None:
        # Keep cancellation idempotent after the Run has already reached a terminal state.
        run = await manager.get_by_message_id(normalized_message_id)
    if run is None:
        raise GatewayError(status.HTTP_404_NOT_FOUND, "RUN_NOT_FOUND", "Run not found")
    try:
        return await manager.request_cancel(run.run_id)
    except RunNotFoundError as exc:
        raise GatewayError(status.HTTP_404_NOT_FOUND, "RUN_NOT_FOUND", "Run not found") from exc


async def prepare_run_stream(request: Request, run_id: str, last_event_id: str | None) -> tuple[StoredRun, bool]:
    """Resolve an existing Run and reject unavailable replay before SSE starts."""

    run = await get_run_or_404(request, run_id)
    result_url = f"/api/sessions/{run.session_id}/runs/{run.run_id}"
    try:
        if last_event_id is not None and (not last_event_id or len(last_event_id) > 128):
            raise InvalidStreamCursor
        cursor_type = await get_stream_bridge(request).validate_owned_resume(
            run_id, last_event_id, pending=run.status is RunStatus.PENDING,
        )
    except (ValueError, StreamReplayUnavailable) as exc:
        invalid = isinstance(exc, InvalidStreamCursor)
        biz_code = "INVALID_LAST_EVENT_ID" if invalid else "STREAM_REPLAY_UNAVAILABLE"
        raise GatewayError(
            status.HTTP_400_BAD_REQUEST if invalid else status.HTTP_410_GONE,
            biz_code,
            "Last-Event-ID is invalid" if invalid else "Complete replay is no longer available",
            detail={"code": biz_code, "run_id": run_id, "result_url": result_url},
            headers={"Content-Location": result_url},
            run_id=run_id,
        ) from exc
    return run, cursor_type in _TERMINAL_EVENTS


async def resumed_sse_consumer(
    request: Request,
    run: StoredRun,
    *,
    last_event_id: str | None,
    terminal_seen: bool = False,
    reservation: SubscriptionReservation | None = None,
) -> AsyncIterator[str]:
    """Observe an existing Run; disconnecting never cancels its execution."""

    if terminal_seen:
        return
    bridge = get_stream_bridge(request)
    result_url = f"/api/sessions/{run.session_id}/runs/{run.run_id}"
    context = PlatformSseContext(
        request_id=run.request_id,
        trace_id=run.trace_id,
        run_id=run.run_id,
        agent_route=run.agent_route,
    )
    subscription = bridge.subscribe(
        run.run_id,
        last_event_id=last_event_id,
        heartbeat_interval=get_app_config(request).stream_bridge.heartbeat_seconds,
        reservation=reservation,
    )
    producer_finished = False
    try:
        async with aclosing(subscription):
            async for item in subscription:
                if await request.is_disconnected():
                    return
                if isinstance(item, StreamGap):
                    yield encode_stream_gap(run.run_id, result_url)
                    return
                if item is HEARTBEAT_SENTINEL:
                    if producer_finished:
                        yield encode_stream_gap(run.run_id, result_url)
                        return
                    producer_finished = await _check_stream_on_heartbeat(request, bridge, run.run_id, last_event_id)
                else:
                    last_event_id = item.id
                    terminal_seen = item.event.type in _TERMINAL_EVENTS
                frame = encode_platform_sse(item, context)
                if frame is not None:
                    yield frame
                if terminal_seen:
                    return
        yield encode_stream_gap(run.run_id, result_url)
    except (ValueError, StreamReplayUnavailable):
        # The buffer may expire or be trimmed between validation and subscription.
        yield encode_stream_gap(run.run_id, result_url)


async def _check_stream_on_heartbeat(
    request: Request, bridge, run_id: str, last_event_id: str | None,
) -> bool:
    """Validate a quiet stream and return whether its producer has finalized.

    A store or transport failure skips this check instead of aborting a
    response that has already started; the next heartbeat repeats it.
    """

    try:
        async with asyncio.timeout(_HEARTBEAT_CHECK_TIMEOUT_SECONDS):
            state = await get_run_manager(request).get_lifecycle(run_id)
    except Exception as exc:
        logger.warning("Stream heartbeat check skipped for run %s (%s)", run_id, type(exc).__name__)
        return False
    if state is None:
        raise StreamReplayUnavailable
    run_status, finalized = state
    try:
        async with asyncio.timeout(_HEARTBEAT_CHECK_TIMEOUT_SECONDS):
            await bridge.validate_owned_resume(run_id, last_event_id, pending=run_status is RunStatus.PENDING)
    except (ValueError, StreamReplayUnavailable):
        raise
    except Exception as exc:
        logger.warning("Stream heartbeat validation skipped for run %s (%s)", run_id, type(exc).__name__)
    return finalized


async def sse_consumer(
    request: Request,
    record: RunRecord,
    *,
    reservation: SubscriptionReservation | None = None,
) -> AsyncIterator[str]:
    """Expose the main-platform event vocabulary without a transport end event."""

    async for frame in resumed_sse_consumer(
        request, record.stored, last_event_id=None, reservation=reservation,
    ):
        yield frame


async def wait_for_run_completion(
    request: Request,
    record: RunRecord,
    *,
    reservation: SubscriptionReservation | None = None,
) -> None:
    """Return once the durable Run is terminal or the caller has gone away.

    The stream is only a low-latency wake-up. It can end before the Run does
    (a gap, a Redis failure, a lost subscriber slot), so the durable row decides.
    """

    try:
        async for _ in resumed_sse_consumer(
            request, record.stored, last_event_id=None, reservation=reservation,
        ):
            pass
    except Exception as exc:
        logger.warning("Wait stream for run %s ended early (%s)", record.run_id, type(exc).__name__)
    delay = _WAIT_POLL_INITIAL_SECONDS
    while True:
        run = await get_run_or_404(request, record.run_id)
        if run.status in TERMINAL_RUN_STATUSES or await request.is_disconnected():
            return
        await asyncio.sleep(delay)
        delay = min(delay * 2, _WAIT_POLL_MAX_SECONDS)
