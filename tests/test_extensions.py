from collections.abc import Awaitable, Callable

import pytest
from langchain.agents.middleware import AgentMiddleware, AgentState, ModelRequest, ModelResponse, TodoListMiddleware
from langchain.tools import tool
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage

from acp_flume import Harness, Limits, ModelError, Result, Run, Turn
from tests.models import Script, call, propose


class _Review(AgentMiddleware[AgentState, Run]):
    async def awrap_model_call(
        self, request: ModelRequest[Run], handler: Callable[[ModelRequest[Run]], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        response = await handler(request)
        if "unverified" in response.result[0].text:
            raise ModelError("Unverified answer")
        return response


async def test_review_before_first_byte() -> None:
    agent = Harness(FakeListChatModel(responses=["unverified"]), middleware=[_Review()], stream_tokens=False)
    with pytest.raises(ModelError, match="Unverified"):
        await anext(agent.astream("query"))


class _RetryOnce(AgentMiddleware[AgentState, Run]):
    async def awrap_model_call(
        self, request: ModelRequest[Run], handler: Callable[[ModelRequest[Run]], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        try:
            return await handler(request)
        except ModelError:
            return await handler(request)


async def test_middleware_retries_still_count_towards_budget() -> None:
    model = Script(responses=[AIMessage(content=""), AIMessage(content="ok")])
    result = await Harness(model, middleware=[_RetryOnce()], limits=Limits(max_model_calls=2)).ainvoke("go")
    assert result.content == "ok"
    assert result.usage.model_calls == 2
    limited = Script(responses=[AIMessage(content="")])
    with pytest.raises(ModelError, match="budget"):
        await Harness(limited, middleware=[_RetryOnce()], limits=Limits(max_model_calls=1)).ainvoke("go")
    assert len(limited.prompts) == 1


async def test_native_planning_middleware_can_return_commands() -> None:
    model = Script(
        responses=[
            propose(call("write_todos", "p", todos=[{"content": "Check evidence", "status": "in_progress"}])),
            AIMessage(content="Ready"),
        ]
    )
    agent = Harness(model, middleware=[TodoListMiddleware()])
    result = await agent.ainvoke("go")
    assert isinstance(result, Result)
    assert result.content == "Ready"
    assert result.usage.tool_calls == 1


async def test_nested_tool_tokens_do_not_leak() -> None:
    @tool
    async def summarize() -> str:
        """Internal summary."""
        model = FakeListChatModel(responses=["private reasoning"])
        return (await model.ainvoke("summarize")).text

    model = Script(responses=[propose(call("summarize", "s")), AIMessage(content="Public answer")])
    events = [e async for e in Harness(model, tools=[summarize]).astream(Turn(query="query"))]
    assert "private" not in repr(events)
    assert "Public answer" in repr(events)
