"""Public turn, event and result contracts. Only the host constructs Turn."""

from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints

type Identifier = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r"\S")]
type StopReason = Literal["completed", "budget", "repeat", "length", "direct"]


class _Schema(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", allow_inf_nan=False, hide_input_in_errors=True)


class Turn(_Schema):
    """The query is user input. Identity and permissions come from the embedding service."""

    query: str = Field(min_length=1, max_length=64_000, pattern=r"\S", repr=False)
    run_id: Identifier = Field(default_factory=lambda: uuid4().hex)
    request_id: Identifier | None = None
    session_id: Identifier | None = None
    user_id: Identifier | None = None
    zone_id: Identifier | None = None
    allowed_tools: frozenset[Identifier] | None = None


class Limits(_Schema):
    max_model_calls: int = Field(default=8, ge=1, le=100)
    max_tool_calls: int = Field(default=12, ge=0, le=100)
    max_identical_calls: int = Field(default=2, ge=1)
    max_tokens: int | None = Field(default=None, ge=1)
    tool_timeout: float = Field(default=30, gt=0)
    max_tool_chars: int = Field(default=16_000, ge=128)


class TextDelta(_Schema):
    message_id: Identifier
    delta: str = Field(min_length=1)


class ToolStarted(_Schema):
    tool_call_id: Identifier
    tool_name: Identifier


class ToolFinished(_Schema):
    tool_call_id: Identifier
    tool_name: Identifier
    success: bool


class Card(_Schema):
    """Explicit, public tool artifact. Raw tool observations stay inside the graph."""

    tool_type: Identifier
    tool_action: Identifier
    tool_result: JsonValue


class Usage(_Schema):
    model_calls: int = Field(ge=0)
    unmetered_calls: int = Field(default=0, ge=0)
    tool_calls: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    cached_tokens: int = Field(ge=0)
    reasoning_tokens: int = Field(ge=0)


class Result(_Schema):
    """Authoritative snapshot, emitted exactly once after a successful turn."""

    message_id: Identifier
    content: str = Field(min_length=1, pattern=r"\S")
    stop_reason: StopReason
    usage: Usage
    cards: tuple[Card, ...]


type Event = TextDelta | ToolStarted | ToolFinished | Card | Result


class ModelError(ValueError):
    """The model did not supply a usable or permitted response."""
