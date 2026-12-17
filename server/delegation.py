"""Delegate once, either to a fixed ACP agent or through a routing model."""

import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware, AgentState, ModelRequest, ModelResponse
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import ToolException

from acp_flume import Event, Harness, ModelError, Result, Run, TextDelta, ToolFinished, ToolStarted, Turn
from acp_flume.acp import build_invoke_acp_agent_tool

from .config import Options


class DirectStream(ABC):
    """One invocation with identical Sluice events for local and bridged agents."""

    tool_name: str

    @abstractmethod
    async def invoke(self, prompt: str) -> str: ...

    async def astream(self, turn: Turn) -> AsyncGenerator[Event]:
        if turn.allowed_tools is not None and self.tool_name not in turn.allowed_tools:
            raise ModelError("Unavailable ACP tool")
        call = ToolStarted(tool_call_id=turn.run_id, tool_name=self.tool_name)
        yield call
        try:
            content = await self.invoke(turn.query)
        except (TimeoutError, ToolException, ValueError):
            yield ToolFinished(**call.model_dump(), success=False)
            raise
        yield ToolFinished(**call.model_dump(), success=True)
        yield TextDelta(message_id=turn.run_id, delta=content)
        usage = Run(turn, tool_calls=1).usage()
        yield Result(message_id=turn.run_id, content=content, stop_reason="direct", usage=usage, cards=())


class DirectAgent(DirectStream):
    """Bind the target at startup. Only the prompt comes from the caller."""

    def __init__(self, options: Options, name: str) -> None:
        if name not in options.acp_agents:
            raise ToolException("Unknown ACP agent")
        if not options.limits.max_tool_calls:
            raise ToolException("ACP delegation requires a tool call")
        self.name = name
        self.timeout = options.limits.tool_timeout
        self.tool = build_invoke_acp_agent_tool(
            {name: options.acp_agents[name]}, max_chars=options.limits.max_tool_chars
        )
        self.tool_name = self.tool.name

    async def invoke(self, prompt: str) -> str:
        async with asyncio.timeout(self.timeout):
            result = await self.tool.ainvoke({"agent": self.name, "prompt": prompt})
        if not isinstance(result, str):
            raise ToolException("Expected a text reply")
        return result


class _RequireDelegation(AgentMiddleware[AgentState, Run]):
    async def awrap_model_call(
        self,
        request: ModelRequest[Run],
        handler: Callable[[ModelRequest[Run]], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        if not isinstance(request.messages[-1], HumanMessage):
            raise ModelError("ACP delegation failed")
        response = await handler(request.override(tool_choice="invoke_acp_agent"))
        message = response.result[0]
        if not isinstance(message, AIMessage) or len(message.tool_calls) != 1:
            raise ModelError("Expected one ACP tool call")
        return response


def delegator(model: BaseChatModel, options: Options) -> Harness:
    delegate = build_invoke_acp_agent_tool(
        options.acp_agents, return_direct=True, max_chars=options.limits.max_tool_chars
    )
    return Harness(
        model,
        tools=[delegate],
        middleware=[_RequireDelegation()],
        # Some local chat templates only render the JSON parameters of a forced tool.
        system_prompt=(
            "调用 invoke_acp_agent 一次。agent 必须是工具说明中的名称，prompt 是独立、完整的任务描述。\n"
            f"{delegate.description}"
        ),
        limits=options.limits,
        stream_tokens=False,
    )
