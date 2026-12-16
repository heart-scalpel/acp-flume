"""One policy around LangChain's model and tool nodes. All mutable state belongs to a run."""

import asyncio
import json
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from langchain.agents.middleware import AgentMiddleware, AgentState, ModelRequest, ModelResponse, ToolCallRequest
from langchain_core.messages import AIMessage, HumanMessage, ToolCall, ToolMessage
from langchain_core.messages.ai import UsageMetadata, add_usage
from langchain_core.tools import BaseTool, ToolException
from langgraph.runtime import Runtime
from langgraph.types import Command, Overwrite

from .types import Card, Limits, ModelError, StopReason, ToolFinished, ToolStarted, Turn, Usage

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class Run:
    """Available to tools as `runtime.context` with `ToolRuntime[Run]`."""

    turn: Turn
    reason: StopReason = "completed"
    model_calls: int = 0
    metered_calls: int = 0
    tool_calls: int = 0
    tokens: UsageMetadata = field(
        default_factory=lambda: UsageMetadata(input_tokens=0, output_tokens=0, total_tokens=0)
    )
    calls: Counter[str] = field(default_factory=Counter, repr=False)
    approved: dict[str, str | None] = field(default_factory=dict, repr=False)

    def usage(self) -> Usage:
        return Usage(
            model_calls=self.model_calls,
            unmetered_calls=self.model_calls - self.metered_calls,
            tool_calls=self.tool_calls,
            input_tokens=self.tokens["input_tokens"],
            output_tokens=self.tokens["output_tokens"],
            total_tokens=self.tokens["total_tokens"],
            cached_tokens=self.tokens.get("input_token_details", {}).get("cache_read", 0),
            reasoning_tokens=self.tokens.get("output_token_details", {}).get("reasoning", 0),
        )


def _signature(call: ToolCall) -> str:
    return json.dumps([call["name"], call["args"]], sort_keys=True, allow_nan=False)


def _check_response(run: Run, response: ModelResponse) -> AIMessage:
    if len(response.result) != 1 or not isinstance(response.result[0], AIMessage):
        raise ModelError("Expected one assistant message")
    message = response.result[0]
    usage = message.usage_metadata
    if usage and usage["total_tokens"] > 0:
        run.tokens = add_usage(run.tokens, usage)
        run.metered_calls += 1

    metadata = message.response_metadata
    details = metadata.get("incomplete_details")
    finish = metadata.get("finish_reason") or metadata.get("stop_reason")
    if not finish and isinstance(details, dict):
        finish = details.get("reason")
    reason = str(finish).lower()
    if reason in {"content_filter", "safety", "blocked", "recitation"}:
        raise ModelError("Provider blocked the response")
    if message.invalid_tool_calls:
        raise ModelError("Invalid tool call")
    if reason in {"length", "max_tokens", "max_output_tokens"} or metadata.get("status") == "incomplete":
        if message.tool_calls:
            raise ModelError("Provider truncated the tool call")
        run.reason = "length"
    if not message.tool_calls and not message.text.strip():
        raise ModelError("Empty assistant message")
    return message


def _observation(result: ToolMessage | Command[str], call_id: str) -> ToolMessage:
    if isinstance(result, ToolMessage):
        return result
    if isinstance(result, Command) and isinstance(result.update, dict):
        for msg in result.update.get("messages", ()):
            if isinstance(msg, ToolMessage) and msg.tool_call_id == call_id:
                return msg
    raise TypeError("Expected a ToolMessage or a Command containing its ToolMessage")


class RunPolicy[State: AgentState](AgentMiddleware[State, Run]):
    def __init__(self, limits: Limits) -> None:
        self.limits = limits

    async def abefore_agent(self, state: AgentState, runtime: Runtime[Run]) -> dict[str, object] | None:
        """Close any previous dispatch interrupted between the model and tool checkpoints."""
        messages = state["messages"]
        index = len(messages) - 2  # The last message is this turn's query.
        answered = set()
        while index >= 0 and isinstance(reply := messages[index], ToolMessage):
            answered.add(reply.tool_call_id)
            index -= 1
        if index < 0 or not isinstance(proposal := messages[index], AIMessage):
            return None
        missing = [
            ToolMessage(
                content="Interrupted. Outcome unknown. Verify before repeating this operation.",
                name=call["name"],
                tool_call_id=call_id,
                status="error",
            )
            for call in proposal.tool_calls
            if (call_id := call.get("id")) and call_id not in answered
        ]
        if not missing:
            return None
        logger.warning("run=%s interrupted_calls=%d", runtime.context.turn.run_id, len(missing))
        return {"messages": Overwrite([*messages[:-1], *missing, messages[-1]])}

    def _check_batch(self, run: Run, message: AIMessage, visible: dict[str, BaseTool]) -> None:
        """Admit the entire batch before LangGraph fans out calls in parallel."""
        batch: dict[str, str] = {}
        for call in message.tool_calls:
            if call["name"] not in visible:
                raise ModelError("Model requested an unavailable tool")
            if visible[call["name"]].return_direct and len(message.tool_calls) != 1:
                raise ModelError("A direct-return tool must be called alone")
            call_id = call.get("id")
            if not call_id or not call_id.strip() or len(call_id) > 256 or call_id in run.approved or call_id in batch:
                raise ModelError("Missing, invalid or duplicate tool call ID")
            key = _signature(call)
            batch[call_id] = key
            run.calls[key] += 1
            if run.calls[key] > self.limits.max_identical_calls:
                run.reason = "repeat"

        if run.tool_calls + len(message.tool_calls) > self.limits.max_tool_calls:
            run.reason = "budget"
        if self.limits.max_tokens is not None and (
            run.metered_calls != run.model_calls or run.tokens["total_tokens"] >= self.limits.max_tokens
        ):
            run.reason = "budget"
        if run.reason == "completed":
            run.approved.update(batch)

    async def awrap_model_call(
        self,
        request: ModelRequest[Run],
        handler: Callable[[ModelRequest[Run]], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        run = request.runtime.context
        allowed = run.turn.allowed_tools
        tools = [t for t in request.tools if isinstance(t, BaseTool) and (allowed is None or t.name in allowed)]
        if tools and (
            run.model_calls + 1 >= self.limits.max_model_calls or run.tool_calls >= self.limits.max_tool_calls
        ):
            run.reason = "budget"

        while run.model_calls < self.limits.max_model_calls:
            if run.reason != "completed":
                tools = []
                hint = HumanMessage(
                    content="Stop calling tools. Answer now from available evidence and state any gaps."
                )
                request = request.override(messages=[*request.messages, hint])
            run.model_calls += 1
            response = await handler(request.override(tools=[*tools]))
            message = _check_response(run, response)
            if not message.tool_calls:
                return response
            self._check_batch(run, message, {t.name: t for t in tools})
            if run.reason == "completed":
                return response
            # Discard the rejected proposal without adding dangling calls to history.
        raise ModelError("Model call budget exhausted")

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[str]]],
    ) -> ToolMessage | Command[str]:
        run: object = request.runtime.context
        if not isinstance(run, Run):
            raise RuntimeError("Missing run context")
        name, call_id = request.tool_call["name"], request.tool_call.get("id")
        if not call_id or not request.tool or run.approved.get(call_id) != _signature(request.tool_call):
            raise ModelError("Unapproved tool call")
        run.approved[call_id] = None
        run.tool_calls += 1
        emit = request.runtime.stream_writer
        emit(ToolStarted(tool_call_id=call_id, tool_name=name))
        success = False
        try:
            async with asyncio.timeout(self.limits.tool_timeout):
                result = await handler(request)
            observation = _observation(result, call_id)
            if observation.status == "error":
                # LangGraph's validation error includes raw arguments. Never echo them.
                logger.warning("run=%s tool=%s rejected", run.turn.run_id, name)
                return ToolMessage(
                    content="Tool rejected the call. Check the inputs.", name=name, tool_call_id=call_id, status="error"
                )
            if isinstance(observation.artifact, Card):
                card = observation.artifact
                observation.artifact = None
            else:
                card = None
            limit = self.limits.max_tool_chars
            if len(observation.text) > limit:
                marker = "\n[truncated]"
                observation.content = observation.text[: limit - len(marker)] + marker
            success = True
        except (TimeoutError, ToolException) as exc:
            logger.warning("run=%s tool=%s error=%s", run.turn.run_id, name, type(exc).__name__)
            detail = "timed out" if isinstance(exc, TimeoutError) else "failed"
            return ToolMessage(content=f"Tool {detail}.", name=name, tool_call_id=call_id, status="error")
        finally:
            emit(ToolFinished(tool_call_id=call_id, tool_name=name, success=success))
        if card:
            emit(card)
        return result
