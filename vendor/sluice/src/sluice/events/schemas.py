from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sluice.events.catalog import EventType


class _StrictEventPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class RetractPayload(_StrictEventPayload):
    reason: str = Field(min_length=1, max_length=128)
    violation_type: str = Field(min_length=1, max_length=128)
    replacement_text: str = Field(min_length=1, max_length=8192)


class AppendDisclaimerPayload(_StrictEventPayload):
    text: str = Field(min_length=1, max_length=4096)


class GuardrailTriggeredPayload(_StrictEventPayload):
    stage: str = Field(min_length=1, max_length=64)
    action: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=512)


_STRICT_PAYLOAD_TYPES: dict[EventType, type[_StrictEventPayload]] = {
    EventType.RETRACT: RetractPayload,
    EventType.APPEND_DISCLAIMER: AppendDisclaimerPayload,
    EventType.GUARDRAIL_TRIGGERED: GuardrailTriggeredPayload,
}


def validate_event_payload(event_type: EventType, data: dict[str, Any]) -> dict[str, Any]:
    """Validate generic control payloads while copying opaque payloads unchanged."""

    payload_type = _STRICT_PAYLOAD_TYPES.get(event_type)
    if payload_type is None:
        return dict(data)
    try:
        payload = payload_type.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"Invalid payload for event: {event_type.value}") from exc
    return payload.model_dump(mode="json")


@dataclass(frozen=True, slots=True)
class StableEvent:
    type: EventType
    data: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "data", validate_event_payload(self.type, self.data))
