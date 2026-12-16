import logging
import time
from datetime import UTC, datetime

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from sluice.core.tracing import parse_traceparent

logger = logging.getLogger(__name__)


class RunRequestTimingMiddleware:
    """Log create-Run HTTP ingress, first streamed token, and response timing."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        endpoint = _create_run_endpoint(scope)
        if endpoint is None:
            await self.app(scope, receive, send)
            return

        received_at = datetime.now(UTC)
        started_ns = time.perf_counter_ns()
        trace_id = _trace_id(scope)
        status_code: int | None = None
        first_token_sent = False
        completed = False
        logger.info(
            "Gateway request received endpoint=%s received_at=%s trace_id=%s",
            endpoint,
            received_at.isoformat(timespec="milliseconds"),
            trace_id,
        )

        async def send_with_timing(message: Message) -> None:
            nonlocal completed, first_token_sent, status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            is_first_token = (
                endpoint == "stream"
                and not first_token_sent
                and message["type"] == "http.response.body"
                and b"\nevent: message.delta\n" in b"\n" + message.get("body", b"")
            )
            await send(message)
            if is_first_token:
                first_token_sent = True
                duration_ms = (time.perf_counter_ns() - started_ns) / 1_000_000
                logger.info(
                    "Gateway first token sent endpoint=%s received_at=%s "
                    "time_to_first_token_ms=%.3f trace_id=%s",
                    endpoint,
                    received_at.isoformat(timespec="milliseconds"),
                    duration_ms,
                    trace_id,
                )
            if (
                not completed
                and message["type"] == "http.response.body"
                and not message.get("more_body", False)
            ):
                completed = True
                duration_ms = (time.perf_counter_ns() - started_ns) / 1_000_000
                logger.info(
                    "Gateway request completed endpoint=%s received_at=%s "
                    "duration_ms=%.3f status_code=%s trace_id=%s",
                    endpoint,
                    received_at.isoformat(timespec="milliseconds"),
                    duration_ms,
                    status_code,
                    trace_id,
                )

        await self.app(scope, receive, send_with_timing)


def _create_run_endpoint(scope: Scope) -> str | None:
    if scope["type"] != "http" or scope.get("method") != "POST":
        return None
    path = scope.get("path", "")
    if path.startswith("/api/runs/stream/"):
        return "stream"
    if path.startswith("/api/runs/wait/"):
        return "wait"
    return None


def _trace_id(scope: Scope) -> str:
    traceparent = next(
        (value for key, value in scope.get("headers", ()) if key.lower() == b"traceparent"),
        None,
    )
    if traceparent is None:
        return "unknown"
    try:
        return parse_traceparent(traceparent.decode("ascii")).trace_id
    except (UnicodeDecodeError, ValueError):
        return "unknown"
