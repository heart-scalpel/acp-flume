"""Only the model boundary is scripted. LangGraph schedules actual tool invocations."""

from collections.abc import Sequence
from typing import Self

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolCall
from langchain_core.outputs import ChatResult
from langchain_core.tools import BaseTool
from pydantic import Field


class Script(FakeMessagesListChatModel):
    prompts: list[list[BaseMessage]] = Field(default_factory=list)
    bindings: list[list[str]] = Field(default_factory=list)

    def bind_tools(self, tools: Sequence[object], *, tool_choice: str | None = None, **kwargs: object) -> Self:
        self.bindings.append([t.name for t in tools if isinstance(t, BaseTool)])
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: object,
    ) -> ChatResult:
        self.prompts.append(messages)
        if len(self.prompts) > len(self.responses):
            raise AssertionError("Unexpected extra model invocation")
        return super()._generate(messages, stop, run_manager, **kwargs)


def call(name: str, call_id: str, **args: object) -> ToolCall:
    return ToolCall(name=name, id=call_id, args=args)


def propose(*calls: ToolCall) -> AIMessage:
    return AIMessage(content="", tool_calls=list(calls))
