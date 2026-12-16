import json
from dataclasses import dataclass
from typing import Any

from sluice.events import EventType, StableEvent
from sluice.streaming import BridgeHeartbeat, StreamEvent

_INTERNAL_EVENTS = frozenset({EventType.AGENT_UPDATED, EventType.HANDOFF_COMPLETED})


@dataclass(frozen=True, slots=True)
class PlatformSseContext:
    request_id: str
    trace_id: str | None
    run_id: str
    agent_route: str


def encode_platform_sse(
    item: StreamEvent | BridgeHeartbeat,
    context: PlatformSseContext,
) -> str | None:
    """Map Gateway stable internal events to the main-platform SSE contract."""

    if isinstance(item, BridgeHeartbeat):
        return ": heartbeat\n\n"

    mapped = map_platform_event(item.event, context)
    if mapped is None:
        return None
    event_name, payload = mapped
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"id: {item.id}\nevent: {event_name}\ndata: {encoded}\n\n"


def map_platform_event(
    event: StableEvent,
    context: PlatformSseContext,
) -> tuple[str, dict[str, Any]] | None:
    """Share the public event name and complete payload with transport and observability."""

    mapped = _map_event(event.type, event.data)
    if mapped is None:
        return None
    event_name, event_data = mapped
    payload = {
        "request_id": context.request_id,
        "trace_id": context.trace_id,
        "run_id": context.run_id,
        "agent": context.agent_route,
        **event_data,
    }
    return event_name, payload


def encode_stream_gap(run_id: str, result_url: str) -> str:
    """A transport-only control frame; it must not advance the event cursor."""

    payload = {"code": "STREAM_REPLAY_UNAVAILABLE", "run_id": run_id, "result_url": result_url}
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: stream.gap\ndata: {encoded}\n\n"


def _map_event(event_type: EventType, data: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    if event_type in _INTERNAL_EVENTS:
        return None
    if event_type is EventType.AGENT_STARTED:
        return event_type.value, {}
    if event_type is EventType.MESSAGE_DELTA:
        return event_type.value, _pick(data, "message_id", "delta")
    if event_type is EventType.MESSAGE_COMPLETED:
        # Only display snapshots reach the bridge; final chunks stay in the supervisor.
        return event_type.value, {
            **_pick(data, "message_id"),
            "output": _pick(data, "content", "effects"),
        }
    if event_type is EventType.MESSAGE_RICH_TEXT:
        return event_type.value, _pick(data, "message_id", "rich_text")
    if event_type is EventType.TOOL_CALLED:
        return event_type.value, _tool_data(data, completed=False)
    if event_type is EventType.TOOL_RESULT:
        return event_type.value, _tool_data(data, completed=True)
    if event_type is EventType.GUARDRAIL_TRIGGERED:
        return event_type.value, {
            "rule_ids": [data["reason"]],
            "action": data["action"],
        }
    if event_type is EventType.RETRACT:
        return event_type.value, _pick(
            data,
            "reason",
            "violation_type",
            "replacement_text",
        )
    if event_type is EventType.APPEND_DISCLAIMER:
        return event_type.value, _pick(data, "text")
    if event_type is EventType.SHOW_CARD:
        return event_type.value, _pick(data, "tool_type", "tool_action", "tool_result")
    if event_type is EventType.AGENT_FINISHED:
        return event_type.value, {"status": "success", "finish_reason": "completed"}
    if event_type is EventType.RUN_FAILED and data.get("reason") == "timeout":
        # 0.1.1 reported timeouts as a plain failure; keep code and message for those callers.
        return _agent_error("AGENT_TIMEOUT", "Agent execution failed", code="AGENT_EXECUTION_FAILED")
    if event_type is EventType.RUN_FAILED:
        return _agent_error("AGENT_EXECUTION_FAILED", "Agent execution failed")
    if event_type is EventType.RUN_INTERRUPTED:
        return _agent_error("AGENT_INTERRUPTED", "Agent execution interrupted")
    raise ValueError(f"Unmapped platform event: {event_type}")


def _agent_error(biz_code: str, message: str, *, code: str | None = None) -> tuple[str, dict[str, Any]]:
    # ``code`` predates ``biz_code`` and keeps its 0.1.1 value for existing callers.
    return "agent.error", {
        "biz_code": biz_code,
        "code": code or biz_code,
        "message": message,
        "retryable": False,
    }


def _pick(data: dict[str, Any], *names: str) -> dict[str, Any]:
    return {name: data[name] for name in names if name in data}


def _tool_data(data: dict[str, Any], *, completed: bool) -> dict[str, Any]:
    public = _pick(data, "tool_call_id", "tool_name", "status_text")
    if "tool_name" not in public and "tool_id" in data:
        public["tool_name"] = data["tool_id"]
    if completed:
        public["success"] = data.get("success") is True
    return public
