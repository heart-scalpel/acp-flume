import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, JsonValue, model_validator

from sluice.core.ids import validate_session_id
from sluice.platform_context import resolve_platform_message_id
from sluice.runs import DisconnectMode, RunStatus
from sluice.runs.store import StoredRun

RUN_INPUTS_MAX_BYTES = 256 * 1024


def _json_size(value: JsonValue) -> int:
    try:
        serialized = json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    except ValueError as exc:
        raise ValueError("run inputs must contain only finite JSON numbers") from exc
    return len(serialized.encode("utf-8"))


class PlatformRunRequest(BaseModel):
    """Platform-owned dictionaries passed to an Agent.

    ``session_id`` and ``message_id`` are read from the top level first, then
    from ``business_input.session_id`` and ``platform_input.message_id``.
    """

    model_config = ConfigDict(extra="forbid")

    session_id: str | None = None
    message_id: str | None = None
    platform_input: dict[str, JsonValue]
    business_input: dict[str, JsonValue]

    @model_validator(mode="after")
    def validate_public_contract(self) -> "PlatformRunRequest":
        if self.session_id is not None:
            try:
                validate_session_id(self.session_id)
            except ValueError as exc:
                raise ValueError("session_id must contain 1-64 letters, digits, _ or -") from exc
        else:
            session_id = self.business_input.get("session_id")
            if session_id is not None:
                if not isinstance(session_id, str):
                    raise ValueError("business_input.session_id must be a string or null")
                try:
                    validate_session_id(session_id)
                except ValueError as exc:
                    raise ValueError(
                        "business_input.session_id must contain 1-64 letters, digits, _ or -"
                    ) from exc
                self.session_id = session_id

        self.message_id = resolve_platform_message_id(
            {"message_id": self.message_id}
        ) or resolve_platform_message_id(self.platform_input)

        run_inputs = {"platform_input": self.platform_input, "business_input": self.business_input}
        if _json_size(run_inputs) > RUN_INPUTS_MAX_BYTES:
            raise ValueError(f"run inputs must not exceed {RUN_INPUTS_MAX_BYTES} bytes")
        return self


class RunResponse(BaseModel):
    run_id: str
    session_id: str
    request_id: str
    agent_route: str
    status: RunStatus
    on_disconnect: DisconnectMode
    output: Any = None
    error: str | None = None
    trace_id: str | None = None
    created_at: datetime
    updated_at: datetime
    cancel_requested_at: datetime | None = None
    finalized_at: datetime | None = None
    stream_state: str = "uninitialized"

    @classmethod
    def from_stored(cls, run: StoredRun) -> "RunResponse":
        return cls(
            run_id=run.run_id,
            session_id=run.session_id,
            request_id=run.request_id,
            agent_route=run.agent_route,
            status=run.status,
            on_disconnect=run.on_disconnect,
            output=run.output,
            error=run.error,
            trace_id=run.trace_id,
            created_at=run.created_at,
            updated_at=run.updated_at,
            cancel_requested_at=run.cancel_requested_at,
            finalized_at=run.finalized_at,
            stream_state=run.stream_state,
        )
