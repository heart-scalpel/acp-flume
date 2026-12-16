import asyncio
from contextlib import aclosing

import pytest
from langchain.tools import tool
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import ToolException

from acp_flume import Harness, Limits, ModelError, Result, TextDelta, ToolFinished, ToolStarted, Turn
from tests.models import Script, call, propose


@pytest.mark.parametrize("reason", ["repeat", "budget", "tokens"])
async def test_rejected_batches_do_not_partially_run(reason: str) -> None:
    executed: list[str] = []

    @tool
    async def read(q: str) -> str:
        """Read a fact."""
        executed.append(q)
        return "fact"

    proposal = propose(call("read", "a", q="x"), call("read", "b", q="x" if reason == "repeat" else "y"))
    proposal.usage_metadata = {"input_tokens": 5, "output_tokens": 4, "total_tokens": 9}
    limits = Limits(
        max_tokens=8 if reason == "tokens" else None,
        max_tool_calls=1 if reason == "budget" else 2,
        max_identical_calls=1,
    )
    model = Script(responses=[proposal, AIMessage(content="insufficient evidence")])
    agent = Harness(model, tools=[read], limits=limits)
    delta, result = [event async for event in agent.astream("go")]
    assert isinstance(delta, TextDelta)
    assert isinstance(result, Result)
    assert executed == []
    assert result.stop_reason == ("repeat" if reason == "repeat" else "budget")
    assert result.usage.tool_calls == 0
    assert result.usage.total_tokens == 9
    assert result.usage.model_calls == 2
    assert model.bindings == [["read"]]
    assert not any(isinstance(m, AIMessage) for m in model.prompts[-1])


async def test_repeat_limit_spans_steps_and_ignores_argument_order() -> None:
    @tool
    async def read(left: int, right: int) -> str:
        """Read two things."""
        return str(left + right)

    model = Script(
        responses=[
            propose(call("read", "a", left=1, right=2)),
            propose(call("read", "b", right=2, left=1)),
            AIMessage(content="three"),
        ]
    )
    result = await Harness(model, tools=[read], limits=Limits(max_identical_calls=1)).ainvoke("go")
    assert result.stop_reason == "repeat"
    assert result.usage.tool_calls == 1
    assert result.usage.model_calls == 3


async def test_parallel_tools_and_no_call_after_budget() -> None:
    ready = asyncio.Event()
    seen: set[str] = set()

    @tool
    async def read(q: str) -> str:
        """Read a fact."""
        seen.add(q)
        if len(seen) == 2:
            ready.set()
        await ready.wait()
        return q

    model = Script(
        responses=[
            propose(call("read", "a", q="x"), call("read", "b", q="y")),
            AIMessage(content="both"),
        ]
    )
    agent = Harness(model, tools=[read], limits=Limits(max_tool_calls=2, tool_timeout=1))
    events = [e async for e in agent.astream("go")]
    result = events[-1]
    assert isinstance(result, Result)
    assert result.stop_reason == "budget"
    assert result.usage.tool_calls == 2
    assert {e.tool_call_id for e in events if isinstance(e, ToolStarted)} == {"a", "b"}
    assert {e.tool_call_id for e in events if isinstance(e, ToolFinished) and e.success} == {"a", "b"}
    assert len(events) == 6
    assert model.bindings == [["read"]]


@pytest.mark.parametrize("kind", ["duplicate", "missing", "denied", "unknown", "length", "safety", "direct_sibling"])
async def test_invalid_proposals_rejected_before_side_effects(kind: str) -> None:
    executed: list[str] = []

    @tool
    async def load() -> str:
        """Read the results."""
        executed.append("load")
        return "ok"

    @tool(return_direct=True)
    async def ask() -> str:
        """Ask a question."""
        executed.append("ask")
        return "What topic?"

    name = {"unknown": "missing", "denied": "ask", "direct_sibling": "ask"}.get(kind, "load")
    proposal = propose(call("load", "a"), call(name, {"missing": "", "duplicate": "a"}.get(kind, "b")))
    if kind in ("length", "safety"):
        proposal.response_metadata = {"finish_reason": kind}
    model = Script(responses=[proposal, AIMessage(content="unexpected")])
    agent = Harness(model, tools=[load, ask])
    with pytest.raises(ModelError):
        await agent.ainvoke(Turn(query="go", allowed_tools=frozenset({"load"}) if kind == "denied" else None))
    assert executed == []
    if kind == "denied":
        assert model.bindings == [["load"]]


@pytest.mark.parametrize("kind", ["timeout", "recoverable", "invalid"])
async def test_tool_failure_is_bounded_and_does_not_disclose_details(
    kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    cleaned = asyncio.Event()

    @tool
    async def slow(value: int) -> str:
        """Read a value."""
        try:
            if kind == "recoverable":
                raise ToolException("token-secret")
            await asyncio.Event().wait()
            return str(value)
        finally:
            cleaned.set()

    model = Script(
        responses=[
            propose(call("slow", "a", value="token-secret" if kind == "invalid" else 1)),
            AIMessage(content="failed"),
        ]
    )
    events = [e async for e in Harness(model, tools=[slow], limits=Limits(tool_timeout=0.03)).astream("run")]
    assert events[1] == ToolFinished(tool_name="slow", tool_call_id="a", success=False)
    observation = model.prompts[1][-1]
    assert isinstance(observation, ToolMessage) and observation.status == "error"
    assert "token-secret" not in observation.text + repr(events) + caplog.text
    assert cleaned.is_set() == (kind != "invalid")


async def test_cancellation_propagates_to_async_tool() -> None:
    started, stopped = asyncio.Event(), asyncio.Event()

    @tool
    async def read() -> str:
        """Start a read."""
        try:
            started.set()
            await asyncio.Event().wait()
            return "done"
        finally:
            stopped.set()

    agent = Harness(Script(responses=[propose(call("read", "a"))]), tools=[read])
    task = asyncio.create_task(agent.ainvoke("go"))
    async with asyncio.timeout(3):
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await stopped.wait()


async def test_long_tool_results_are_bounded() -> None:
    @tool
    def read() -> str:
        """Return a long observation."""
        return "界" * 999

    model = Script(responses=[propose(call("read", "a")), AIMessage(content="ok")])
    await Harness(model, tools=[read], limits=Limits(max_tool_chars=128)).ainvoke("go")
    observation = model.prompts[-1][-1]
    assert len(observation.text) == 128
    assert observation.text.endswith("[truncated]")


async def test_missing_usage_cannot_bypass_opt_in_token_budget() -> None:
    @tool
    async def read() -> str:
        """Should not execute without accounting."""
        raise AssertionError("unmetered batch executed")

    model = Script(responses=[propose(call("read", "a")), AIMessage(content="no evidence")])
    result = await Harness(model, tools=[read], limits=Limits(max_tokens=100)).ainvoke("go")
    assert result.usage.model_calls == result.usage.unmetered_calls == 2
    assert result.usage.tool_calls == 0
    assert result.stop_reason == "budget"


async def test_incomplete_finish_reasons() -> None:
    def partial(reason: str) -> AIMessage:
        return AIMessage(
            content="partial", response_metadata={"status": "incomplete", "incomplete_details": {"reason": reason}}
        )

    model = Script(responses=[partial("max_output_tokens"), partial("content_filter")])
    agent = Harness(model, stream_tokens=False)
    assert (await agent.ainvoke("go")).stop_reason == "length"
    with pytest.raises(ModelError, match="blocked"):
        await anext(agent.astream("go"))


async def test_closing_stream_cancels_active_tool() -> None:
    started, stopped = asyncio.Event(), asyncio.Event()

    @tool
    async def read() -> str:
        """Wait for cancellation."""
        started.set()
        try:
            await asyncio.Event().wait()
            return "unreachable"
        finally:
            stopped.set()

    model = Script(responses=[propose(call("read", "a"))])
    agent = Harness(model, tools=[read])
    async with asyncio.timeout(3):
        async with aclosing(agent.astream("query")) as stream:
            assert isinstance(await anext(stream), ToolStarted)
            await started.wait()
        await stopped.wait()
    assert len(model.prompts) == 1
