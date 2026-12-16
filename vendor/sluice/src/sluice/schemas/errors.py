from typing import Any

from pydantic import BaseModel, ConfigDict


class ErrorBody(BaseModel):
    # GatewayError fields must be declared here before they can reach a response.
    model_config = ConfigDict(extra="forbid")

    biz_code: str
    message: str
    retryable: bool
    retry_after: int | None = None
    run_id: str | None = None
    result_url: str | None = None
    details: list[dict[str, Any]] | None = None


class ErrorResponse(BaseModel):
    """Every non-2xx response. ``detail`` keeps the 0.1.1 value for existing callers."""

    error: ErrorBody
    detail: Any = None


# "default" documents every non-2xx status, so new routes cannot miss it. It also
# stops FastAPI from adding its own HTTPValidationError 422 schema.
ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    "default": {"model": ErrorResponse, "description": "Any error response."},
}
