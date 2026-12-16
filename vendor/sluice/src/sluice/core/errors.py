import logging
from collections.abc import Mapping
from typing import Any

from starlette.responses import JSONResponse

from sluice.core.logging import format_exception_stack
from sluice.schemas.errors import ErrorBody, ErrorResponse

logger = logging.getLogger(__name__)
_UNSET: Any = object()

# Retryable biz codes and their Retry-After seconds; every other code is not retryable.
RETRY_AFTER_SECONDS: dict[str, int] = {
    "SESSION_BUSY": 2,
    "AGENT_BUSY": 1,
    "GATEWAY_BUSY": 1,
    "GATEWAY_UNAVAILABLE": 2,
}


class ApplicationError(RuntimeError):
    """Base class for errors that can be mapped at the Gateway boundary."""


class GatewayError(ApplicationError):
    """An HTTP error rendered in the stable Gateway error envelope.

    ``retryable`` and ``retry_after`` come from ``RETRY_AFTER_SECONDS`` so one
    biz code always has one retry rule. ``retryable`` only says whether the
    identical request may be resent after ``retry_after`` seconds. ``detail``
    keeps the 0.1.1 response value for existing callers and defaults to ``message``.
    """

    def __init__(
        self,
        status_code: int,
        biz_code: str,
        message: str,
        *,
        detail: Any = _UNSET,
        headers: Mapping[str, str] | None = None,
        **extra: Any,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.biz_code = biz_code
        self.message = message
        self.retry_after = RETRY_AFTER_SECONDS.get(biz_code)
        self.retryable = self.retry_after is not None
        self.detail = message if detail is _UNSET else detail
        self.headers = dict(headers or {})
        self.extra = {name: value for name, value in extra.items() if value is not None}

    def to_response(self) -> JSONResponse:
        # 5xx keeps the exception chain locations; messages never reach the log.
        server_error = self.status_code >= 500
        logger.log(
            logging.ERROR if server_error else logging.INFO,
            "Gateway error biz_code=%s status=%s run_id=%s%s",
            self.biz_code,
            self.status_code,
            self.extra.get("run_id"),
            f"\n{format_exception_stack(self)}" if server_error else "",
        )
        optional = {"retry_after": self.retry_after, **self.extra}
        body = ErrorResponse(
            error=ErrorBody(
                biz_code=self.biz_code,
                message=self.message,
                retryable=self.retryable,
                **{name: value for name, value in optional.items() if value is not None},
            ),
            detail=self.detail,
        )
        headers = dict(self.headers)
        if self.retry_after is not None:
            headers["Retry-After"] = str(self.retry_after)
        # exclude_unset drops absent optional fields but keeps None inside detail values.
        return JSONResponse(
            status_code=self.status_code,
            content=body.model_dump(mode="json", exclude_unset=True),
            headers=headers,
        )
