import asyncio
import copy
import logging
from contextlib import ExitStack
from typing import Any

from sluice.agent_protocol import AgentFactory, AgentRequest, AgentRunContext, to_stable_event
from sluice.config import EffectiveRunConfig
from sluice.core.logging import format_exception_stack
from sluice.core.observability import RunTelemetry, TraceEvent
from sluice.core.tracing import TraceContext, new_trace_context
from sluice.events import EventType, StableEvent
from sluice.platform_context import DEFAULT_PLATFORM_USER_ID, build_platform_observation_input
from sluice.platform_sse import PlatformSseContext, map_platform_event
from sluice.runs import RunManager, RunRecord, RunStatus
from sluice.runs.delta_coalescer import DeltaCoalescer
from sluice.runs.store.base import OwnershipLostError, RunRecoveryRequired
from sluice.streaming import StreamBridge

logger = logging.getLogger(__name__)
RUN_EXECUTION_FAILED_ERROR = "Run execution failed"
RUN_TIMEOUT_ERROR = "Run timed out"
# Child of the Run root: from handing the request to the Agent to its first message.delta.
# A Run without a delta never ends this span, so it is dropped rather than exported with
# the Run's duration and skewing TTFT statistics.
AGENT_TTFT_SPAN_NAME = "agent.ttft"


class _RunDeadlineExceeded(TimeoutError):
    """Distinguish the configured Run deadline from an Agent's own timeout error."""


class _StreamDeliveryError(RuntimeError):
    """Keep transport failures inside the supervisor boundary."""


def _record_stream_delivery_failure(
    record: RunRecord,
    *,
    operation: str,
    error: Exception,
) -> None:
    record.stream_delivery_failed = True
    logger.error(
        "Stream delivery failed for run %s during %s (%s)",
        record.run_id,
        operation,
        type(error).__name__,
    )


async def supervise_run(
    record: RunRecord,
    *,
    manager: RunManager,
    effective_config: EffectiveRunConfig,
    trace_context: TraceContext | None = None,
    user_id: str = DEFAULT_PLATFORM_USER_ID,
    zone_id: str = "",
    stream_bridge: StreamBridge,
    agent_factory: AgentFactory,
    event_recorder: RunTelemetry | None = None,
    runtime_lease: Any | None = None,
    delta_coalesce_ms: float = 0,
) -> None:
    """Supervise one admitted run and own its public lifecycle and stream end."""

    persist_output = effective_config.agent.output_destination == "postgres"
    resolved_trace_context = trace_context or new_trace_context()
    sse_context = PlatformSseContext(
        request_id=record.stored.request_id,
        trace_id=resolved_trace_context.trace_id,
        run_id=record.run_id,
        agent_route=record.stored.agent_route,
    )
    observation_scope = ExitStack()
    event_sequence = 0
    event_group = None
    ttft_group = None
    run_span = None
    try:
        if event_recorder is not None and event_recorder.enabled:
            identity = {"runId": record.run_id}
            if record.stored.message_id is not None:
                identity["messageId"] = record.stored.message_id
            run_span = observation_scope.enter_context(event_recorder.scope(
                name=effective_config.workflow_name,
                trace_id=resolved_trace_context.trace_id,
                user_id=user_id,
                session_id=record.stored.session_id,
                metadata=identity,
                platform_observation_input=build_platform_observation_input(record.stored.platform_input),
            ))
            event_group = event_recorder.group(effective_config.sse_span_name, parent=run_span)
            ttft_group = event_recorder.group(AGENT_TTFT_SPAN_NAME, parent=run_span)
    except Exception as exc:
        logger.warning("Failed to start Run telemetry (%s)", type(exc).__name__)

    def record_ttft(name: str) -> None:
        nonlocal ttft_group
        if ttft_group is None:
            return
        metadata: dict[str, Any] = {"source": "ttft", "runId": record.run_id}
        if record.stored.message_id is not None:
            metadata["messageId"] = record.stored.message_id
        try:
            ttft_group.record(TraceEvent(
                name=name,
                trace_id=resolved_trace_context.trace_id,
                user_id=user_id,
                session_id=record.stored.session_id,
                output={},
                metadata=metadata,
            ))
            if name == "agent.first_token":
                ttft_group.close()
                ttft_group = None
        except Exception as exc:
            logger.warning("Failed to record TTFT observation (%s)", type(exc).__name__)
            ttft_group = None

    publish_unconfirmed = False

    async def publish(event: StableEvent) -> None:
        nonlocal event_sequence, publish_unconfirmed
        if publish_unconfirmed:
            return
        try:
            await manager.publish(record, stream_bridge, event)
        except OwnershipLostError:
            raise
        except TimeoutError as exc:
            # XADD may have committed. Continue collecting the Agent result, then
            # seal the stream with a gap. Replaying the delta could duplicate text.
            publish_unconfirmed = True
            _record_stream_delivery_failure(record, operation="event publish", error=exc)
            return
        except Exception as exc:
            _record_stream_delivery_failure(record, operation="event publish", error=exc)
            raise _StreamDeliveryError from None

        # Observe production once, independent of subscribers, replay, and disconnects.
        # Mapping/export failures must never change Run status or suppress stream end.
        if event_group is not None:
            try:
                mapped = map_platform_event(event, sse_context)
                if mapped is not None:
                    event_sequence += 1
                    name, payload = mapped
                    metadata: dict[str, Any] = {
                        "source": "sse",
                        "runId": record.run_id,
                        "sequence": event_sequence,
                    }
                    if record.stored.message_id is not None:
                        metadata["messageId"] = record.stored.message_id
                    event_group.record(TraceEvent(
                        name=name,
                        trace_id=resolved_trace_context.trace_id,
                        user_id=user_id,
                        session_id=record.stored.session_id,
                        output=payload,
                        metadata=metadata,
                    ))
            except Exception as exc:
                logger.warning("Failed to record SSE observation (%s)", type(exc).__name__)

    coalescer = DeltaCoalescer(publish, delta_coalesce_ms / 1000.0, name=f"delta-flush:{record.run_id}")

    async def close_coalescer_best_effort() -> None:
        # Buffered text is display-only; terminal truth must not depend on it.
        try:
            await coalescer.aclose()
        except Exception as exc:
            logger.warning("Buffered delta flush failed for run %s (%s)", record.run_id, type(exc).__name__)

    async def publish_best_effort(event: StableEvent) -> None:
        try:
            await publish(event)
        except _StreamDeliveryError:
            pass

    async def publish_terminal(status: RunStatus) -> None:
        if status is RunStatus.SUCCESS:
            event = StableEvent(EventType.AGENT_FINISHED)
        elif status is RunStatus.INTERRUPTED:
            event = StableEvent(EventType.RUN_INTERRUPTED)
        elif status is RunStatus.TIMEOUT:
            event = StableEvent(EventType.RUN_FAILED, {"reason": "timeout"})
        else:
            event = StableEvent(EventType.RUN_FAILED)
        await publish_best_effort(event)

    try:
        await manager.initialize_stream(record, stream_bridge)
        if not await manager.start(record, trace_id=resolved_trace_context.trace_id):
            if record.abort_event.is_set():
                await manager.finish(record, status=RunStatus.INTERRUPTED, error="Run cancelled")
            return
        await publish(StableEvent(EventType.AGENT_STARTED))
        request = AgentRequest(
            run=AgentRunContext(
                run_id=record.run_id,
                session_id=record.stored.session_id,
                request_id=record.stored.request_id,
                message_id=record.stored.message_id,
                user_id=user_id,
                zone_id=zone_id,
                created_at=record.stored.created_at,
                trace_context=resolved_trace_context,
            ),
            platform_input=copy.deepcopy(record.stored.platform_input),
            business_input=copy.deepcopy(record.stored.business_input),
            effective_config=effective_config,
        )
        agent = agent_factory()
        output: Any = None
        final_chunk_seen = False
        record_ttft("agent.invoked")
        try:
            deadline = asyncio.timeout(effective_config.timeout_seconds)
            async with deadline:
                async for chunk in agent.astream(request):
                    if final_chunk_seen:
                        raise ValueError("Agent emitted a chunk after its final chunk")
                    if chunk.final:
                        await coalescer.flush()
                        final_chunk_seen = True
                        output = chunk.output
                    else:
                        event = to_stable_event(chunk)
                        if event.type is EventType.MESSAGE_DELTA:
                            record_ttft("agent.first_token")
                        await coalescer.push(event)
        except TimeoutError as exc:
            if deadline.expired():
                raise _RunDeadlineExceeded from exc
            raise
        if not final_chunk_seen:
            raise ValueError("Agent stream ended without a final chunk")
        if record.abort_event.is_set():
            await manager.finish(record, status=RunStatus.INTERRUPTED, error="Run cancelled")
        else:
            await manager.finish(record, status=RunStatus.SUCCESS, output=output if persist_output else None)
            if not persist_output and record.stored.status is RunStatus.SUCCESS and run_span is not None:
                try:
                    event_recorder.set_run_output(run_span, output=output)
                except Exception as exc:
                    logger.warning("Failed to record Run output (%s)", type(exc).__name__)
    except RunRecoveryRequired:
        logger.warning("Run %s stopped with an unconfirmed write; awaiting recovery", record.run_id)
    except OwnershipLostError:
        logger.warning("Run %s stopped after losing its lease", record.run_id)
    except _RunDeadlineExceeded:
        await close_coalescer_best_effort()
        await manager.finish(
            record,
            status=RunStatus.TIMEOUT,
            error=RUN_TIMEOUT_ERROR,
        )
    except asyncio.CancelledError:
        await close_coalescer_best_effort()
        if not record.ownership_lost:
            await manager.finish(record, status=RunStatus.INTERRUPTED, error="Run cancelled")
        raise
    except Exception as exc:
        await close_coalescer_best_effort()
        logger.error(
            "Run %s failed (%s)\n%s",
            record.run_id,
            type(exc).__name__,
            format_exception_stack(exc),
        )
        await manager.finish(
            record,
            status=RunStatus.ERROR,
            error=RUN_EXECUTION_FAILED_ERROR,
        )
    finally:
        await close_coalescer_best_effort()
        if record.stored.finalized_at is not None:
            try:
                if not record.stream_delivery_failed:
                    await publish_terminal(record.stored.status)
                await manager.close_owned_stream(record, stream_bridge)
            except Exception as exc:
                logger.warning("Run stream close failed for %s (%s)", record.run_id, type(exc).__name__)
        if event_group is not None:
            try:
                event_group.close()
            except Exception as exc:
                logger.warning("Failed to close SSE observation group (%s)", type(exc).__name__)
        try:
            observation_scope.close()
        except Exception as exc:
            logger.warning("Failed to close Run telemetry (%s)", type(exc).__name__)
        if runtime_lease is not None:
            try:
                await runtime_lease.release()
            except Exception as exc:
                logger.warning(
                    "Runtime generation lease release failed for run %s (%s)",
                    record.run_id,
                    type(exc).__name__,
                )
