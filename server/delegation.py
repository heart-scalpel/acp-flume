"""An opt-in route for callers that require a real delegation and its exact result."""

from collections.abc import Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware, AgentState, ModelRequest, ModelResponse
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage

from acp_flume import Harness, ModelError, Run
from acp_flume.acp import build_invoke_acp_agent_tool

from .config import Options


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
        system_prompt="调用 invoke_acp_agent 一次。agent 必须是工具说明中的名称，prompt 是独立、完整的任务描述。",
        limits=options.limits,
        stream_tokens=False,
    )
