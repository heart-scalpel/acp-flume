"""Compile once, then stream isolated turns through the native LangGraph runtime."""

import hashlib
import json
from collections.abc import AsyncGenerator, Sequence
from contextlib import AsyncExitStack, aclosing

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver

from .runtime import Run, RunPolicy
from .types import Card, Event, Limits, ModelError, Result, TextDelta, ToolFinished, ToolStarted, Turn


class Harness:
    def __init__[State: AgentState](
        self,
        model: BaseChatModel,
        *,
        tools: Sequence[BaseTool] = (),
        system_prompt: str = "",
        limits: Limits | None = None,
        middleware: Sequence[AgentMiddleware[State, Run]] = (),
        checkpointer: BaseCheckpointSaver[str] | BaseCheckpointSaver[int] | BaseCheckpointSaver[float] | None = None,
        namespace: str = "default",
        stream_tokens: bool = True,
    ) -> None:
        limits = limits or Limits()
        registered = [*tools, *(t for m in middleware for t in getattr(m, "tools", ()))]
        names = [t.name for t in registered]
        if len(names) != len(set(names)):
            raise ValueError("Tool names must be unique")
        self._namespace = namespace
        self._stream_tokens = stream_tokens
        self._persistent = checkpointer is not None
        self._direct = {t.name for t in registered if t.return_direct}
        self._recursion_limit = (len(middleware) * 2 + 2) * (limits.max_model_calls + 1) + 2
        self._graph = create_agent(
            model,
            tools=tools,
            system_prompt=system_prompt or None,
            middleware=[*middleware, RunPolicy[State](limits)],
            checkpointer=checkpointer,
            context_schema=Run,
        )

    def _config(self, turn: Turn) -> RunnableConfig:
        metadata = {"flume_run_id": turn.run_id}
        if turn.request_id:
            metadata["request_id"] = turn.request_id
        config = RunnableConfig(recursion_limit=self._recursion_limit, metadata=metadata)
        if self._persistent:
            if turn.session_id is None:
                raise ValueError("A session_id is required with a checkpointer")
            key = json.dumps([self._namespace, turn.user_id, turn.session_id])
            config["configurable"] = {"thread_id": hashlib.sha256(key.encode()).hexdigest()}
        return config

    async def astream(self, turn: Turn | str) -> AsyncGenerator[Event]:
        """Yield live display events followed by a single Result. Failures propagate."""
        if not isinstance(turn, Turn):
            turn = Turn(query=turn)
        run = Run(turn)
        cards: list[Card] = []
        streamed: set[str] = set()
        last = None
        stream = self._graph.astream(
            {"messages": [HumanMessage(content=turn.query)]},
            config=self._config(turn),
            context=run,
            stream_mode=["messages", "custom", "values"] if self._stream_tokens else ["custom", "values"],
            version="v2",
        )
        async with AsyncExitStack() as stack:
            if isinstance(stream, AsyncGenerator):
                stack.push_async_callback(stream.aclose)
            async for part in stream:
                if part["type"] == "messages":
                    msg, meta = part["data"]
                    if meta.get("langgraph_node") == "model" and isinstance(msg, AIMessageChunk) and msg.text:
                        message_id = msg.id or turn.run_id
                        streamed.add(message_id)
                        yield TextDelta(message_id=message_id, delta=msg.text)
                elif part["type"] == "custom":
                    event = part["data"]
                    if isinstance(event, Card):
                        cards.append(event)
                        yield event
                    elif isinstance(event, (ToolStarted, ToolFinished)):
                        yield event
                elif part["type"] == "values":
                    if part.get("interrupts"):
                        raise ModelError("Interrupted graph has no final answer")
                    messages = part["data"]["messages"]
                    last = messages[-1] if messages else None

        if isinstance(last, ToolMessage) and last.name in self._direct and last.status == "success":
            run.reason = "direct"
        elif not isinstance(last, AIMessage) or last.tool_calls:
            raise ModelError("Graph ended without an assistant answer")
        result = Result(
            message_id=last.id or turn.run_id,
            content=last.text,
            stop_reason=run.reason,
            usage=run.usage(),
            cards=tuple(cards),
        )
        if result.message_id not in streamed:
            yield TextDelta(message_id=result.message_id, delta=result.content)
        yield result

    async def ainvoke(self, turn: Turn | str) -> Result:
        """Consume the same execution path as astream and return only its snapshot."""
        async with aclosing(self.astream(turn)) as stream:
            async for event in stream:
                if isinstance(event, Result):
                    return event
        raise RuntimeError("Missing final result")
