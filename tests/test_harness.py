import asyncio
from contextlib import aclosing

import pytest
from langchain.tools import ToolRuntime, tool
from langchain_core.language_models.fake_chat_models import FakeListChatModel, FakeListChatModelError
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from acp_flume import Card, Harness, Limits, ModelError, Result, Run, TextDelta, ToolFinished, ToolStarted, Turn, Usage
from tests.models import Script, call, propose


async def test_token_stream_and_snapshot() -> None:
    agent = Harness(FakeListChatModel(responses=["原文🔍"]))
    *events, result = [event async for event in agent.astream("找证据")]
    assert isinstance(result, Result)
    assert result.content == "原文🔍"
    assert result.stop_reason == "completed"
    assert events == [TextDelta(message_id=result.message_id, delta=c) for c in result.content]
    assert result.usage.model_calls == 1
    assert result.usage.tool_calls == 0


async def test_partial_model_failure_has_no_success_snapshot() -> None:
    agent = Harness(FakeListChatModel(responses=["abcd"], error_on_chunk_number=2))
    async with aclosing(agent.astream("query")) as stream:
        assert isinstance(await anext(stream), TextDelta)
        assert isinstance(await anext(stream), TextDelta)
        with pytest.raises(FakeListChatModelError):
            await anext(stream)


async def test_tool_artifact_only_and_usage() -> None:
    card = Card(tool_type="proof", tool_action="show", tool_result={"quote": "slow"})

    @tool(response_format="content_and_artifact")
    async def lookup(item: int, runtime: ToolRuntime[Run]) -> tuple[str, Card]:
        """Look up one original."""
        assert runtime.context.turn.user_id == "alice"
        assert item == 7
        return "private observation", card

    model = Script(
        responses=[
            AIMessage(
                content="",
                tool_calls=[call("lookup", "a", item=7)],
                usage_metadata={
                    "input_tokens": 5,
                    "output_tokens": 4,
                    "total_tokens": 9,
                    "input_token_details": {"cache_read": 2},
                },
            ),
            AIMessage(
                content=[{"type": "reasoning", "reasoning": "hidden"}, {"type": "text", "text": "Found"}],
                usage_metadata={
                    "input_tokens": 21,
                    "output_tokens": 3,
                    "total_tokens": 24,
                    "output_token_details": {"reasoning": 1},
                },
            ),
        ]
    )
    agent = Harness(model, tools=[lookup], system_prompt="Use evidence")
    events = [event async for event in agent.astream(Turn(query="query", user_id="alice"))]
    result = events[-1]
    assert isinstance(result, Result)
    assert result.usage == Usage(
        model_calls=2,
        tool_calls=1,
        input_tokens=26,
        output_tokens=7,
        total_tokens=33,
        cached_tokens=2,
        reasoning_tokens=1,
    )
    assert result.cards == (card,)
    assert events == [
        ToolStarted(tool_call_id="a", tool_name="lookup"),
        ToolFinished(tool_call_id="a", tool_name="lookup", success=True),
        card,
        TextDelta(message_id=result.message_id, delta="Found"),
        result,
    ]
    assert model.prompts[0][0].text == "Use evidence"
    observation = model.prompts[1][-1]
    assert isinstance(observation, ToolMessage)
    assert observation.content == "private observation"
    assert observation.artifact is None


async def test_checkpoints_are_scoped_and_opt_in() -> None:
    saver = InMemorySaver()
    model = Script(responses=[AIMessage(content=f"a{i}") for i in range(6)])
    agent = Harness(model, checkpointer=saver)
    with pytest.raises(ValueError, match="session_id"):
        await agent.ainvoke("no identity")
    for i, (user, zone) in enumerate([("a", "x"), ("b", "x"), ("a", "y"), ("a", "x")]):
        result = await agent.ainvoke(Turn(query=f"q{i}", session_id="s", user_id=user, zone_id=zone))
        assert result.usage.model_calls == 1
    other = Harness(model, checkpointer=saver, namespace="other")
    await other.ainvoke(Turn(query="q4", session_id="s", user_id="a", zone_id="x"))
    await Harness(model).ainvoke(Turn(query="q5", session_id="s", user_id="a", zone_id="x"))
    assert [[m.text for m in p] for p in model.prompts] == [
        ["q0"],
        ["q1"],
        ["q0", "a0", "q2"],
        ["q0", "a0", "q2", "a2", "q3"],
        ["q4"],
        ["q5"],
    ]


async def test_concurrent_turns_do_not_share_state() -> None:
    @tool(return_direct=True)
    async def identity(runtime: ToolRuntime[Run]) -> str:
        """Return the authenticated user."""
        await asyncio.sleep(0)
        return str(runtime.context.turn.user_id)

    model = Script(responses=[propose(call("identity", "same-id")) for _ in range(10)])
    agent = Harness(model, tools=[identity])
    results = await asyncio.gather(*(agent.ainvoke(Turn(query="who", user_id=str(i))) for i in range(10)))
    assert [r.content for r in results] == list(map(str, range(10)))
    assert all(r.stop_reason == "direct" and r.usage.tool_calls == r.usage.model_calls == 1 for r in results)


@pytest.mark.parametrize("text", ["", "   ", "\t\n", "z" * 64001])
def test_turn_validation(text: str) -> None:
    with pytest.raises(ValidationError):
        Turn(query=text)


def test_strict_limits() -> None:
    for raw in [{"max_model_calls": True}, {"max_tokens": 0}, {"tool_timeout": float("nan")}, {"unknown": 2}]:
        with pytest.raises(ValidationError):
            Limits.model_validate(raw)


@pytest.mark.parametrize(
    "response",
    [
        AIMessage(content="  "),
        AIMessage(content="filtered", response_metadata={"finish_reason": "content_filter"}),
        AIMessage(content="", invalid_tool_calls=[{"name": "oops", "id": "1", "args": "{", "error": "bad"}]),
    ],
)
async def test_no_empty_or_invalid_success(response: AIMessage) -> None:
    with pytest.raises(ModelError):
        await Harness(Script(responses=[response])).ainvoke("test")


async def test_history_contains_no_synthetic_hint() -> None:
    @tool
    def example() -> str:
        """An available tool."""
        return "unused"

    model = Script(responses=[AIMessage(content="first"), AIMessage(content="second")])
    agent = Harness(model, tools=[example], limits=Limits(max_model_calls=1), checkpointer=InMemorySaver())
    for query in ["one", "two"]:
        await agent.ainvoke(Turn(query=query, session_id="s"))
    assert [m.text for m in model.prompts[1] if isinstance(m, HumanMessage)][:-1] == ["one", "two"]


async def test_next_turn_closes_interrupted_checkpoint_without_replaying_tools() -> None:
    executed: list[str] = []

    @tool
    async def write() -> str:
        """Something with side effects."""
        executed.append("write")
        raise ConnectionError("reply lost")

    model = Script(responses=[propose(call("write", "a")), AIMessage(content="verify first"), AIMessage(content="ok")])
    agent = Harness(model, tools=[write], checkpointer=InMemorySaver())
    with pytest.raises(ConnectionError):
        await agent.ainvoke(Turn(query="try", session_id="s"))
    for query in ["status?", "again?"]:
        result = await agent.ainvoke(Turn(query=query, session_id="s"))
        assert result.usage.tool_calls == 0
        history = model.prompts[-1]
        assert isinstance(history[2], ToolMessage)
        assert history[2].status == "error"
        assert history[2].tool_call_id == "a"
        assert "unknown" in history[2].text
        assert sum(isinstance(m, ToolMessage) for m in history) == 1
    assert executed == ["write"]
