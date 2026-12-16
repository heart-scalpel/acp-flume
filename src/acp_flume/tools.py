"""Optional interaction tools. Nothing here is registered by default."""

from typing import Annotated

from langchain.tools import tool
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .types import Card

type _Option = Annotated[str, StringConstraints(min_length=1, max_length=120)]


class _Clarification(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500)
    options: list[_Option] = Field(default_factory=list, max_length=8)

    @field_validator("options")
    @classmethod
    def unique(cls, options: list[str]) -> list[str]:
        if len(set(options)) != len(options):
            raise ValueError("Choices must be distinct")
        return options


@tool(args_schema=_Clarification, return_direct=True, response_format="content_and_artifact")
async def ask_clarification(question: str, options: list[str] | None = None) -> tuple[str, Card]:
    """Ask one essential question and end this turn. Call alone. Choices are optional."""
    choices = options or []
    text = "\n".join([question, *(f"- {choice}" for choice in choices)])
    card = Card(tool_type="clarification", tool_action="ask", tool_result={"question": question, "options": [*choices]})
    return text, card
