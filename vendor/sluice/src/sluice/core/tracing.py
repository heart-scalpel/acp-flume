import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from uuid import uuid4

from opentelemetry.trace import get_current_span

_TRACEPARENT_RE = re.compile(
    r"^(?P<version>[0-9a-f]{2})-(?P<trace_id>[0-9a-f]{32})-"
    r"(?P<parent_id>[0-9a-f]{16})-(?P<trace_flags>[0-9a-f]{2})$"
)


@dataclass(frozen=True, slots=True)
class TraceContext:
    trace_id: str
    group_id: str | None = None
    parent_id: str = field(default_factory=lambda: uuid4().hex[:16])
    trace_flags: str = "00"


_trace_context: ContextVar[TraceContext | None] = ContextVar("outbound_trace_context", default=None)


@contextmanager
def bind_trace_context(context: TraceContext) -> Iterator[None]:
    """Keep outbound trace identity local to this Run and its child tasks."""

    token = _trace_context.set(context)
    try:
        yield
    finally:
        _trace_context.reset(token)


def get_traceparent() -> str | None:
    """Use the current span in this Run, or forward the upstream context."""

    context = _trace_context.get()
    if context is None:
        return None
    span = get_current_span().get_span_context()
    if span.is_valid and f"{span.trace_id:032x}" == context.trace_id:
        return f"00-{context.trace_id}-{span.span_id:016x}-{span.trace_flags:02x}"
    return f"00-{context.trace_id}-{context.parent_id}-{context.trace_flags}"


def parse_traceparent(value: str) -> TraceContext:
    """Validate a version-00 W3C traceparent and return its trace identity."""

    match = _TRACEPARENT_RE.fullmatch(value)
    if match is None or match["version"] != "00":
        raise ValueError("traceparent must be a valid W3C version-00 trace context")
    trace_id = match["trace_id"]
    parent_id = match["parent_id"]
    if trace_id == "0" * 32 or parent_id == "0" * 16:
        raise ValueError("traceparent trace-id and parent-id must be non-zero")
    return TraceContext(trace_id=trace_id, parent_id=parent_id, trace_flags=match["trace_flags"])


def new_trace_context() -> TraceContext:
    return TraceContext(trace_id=uuid4().hex)
