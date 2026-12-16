"""Optional bridge. Import this module only in a host with sluice-gateway installed."""

from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import dataclass

from sluice import AgentChunk, AgentFactory, AgentRequest, EventType

from .harness import Harness
from .types import Card, Result, TextDelta, ToolFinished, ToolStarted, Turn


def to_turn(request: AgentRequest) -> Turn:
    """Map only the query and the resolved context. Payloads cannot select tools or models."""
    run = request.run
    query = request.platform_input.get("query", request.business_input.get("query"))
    if not isinstance(query, str):
        raise ValueError("Expected a query string")
    return Turn(
        query=query,
        run_id=run.run_id,
        request_id=run.request_id,
        session_id=run.session_id,
        user_id=run.user_id,
        zone_id=run.zone_id or None,
    )


_DISPLAY = {
    TextDelta: EventType.MESSAGE_DELTA,
    ToolStarted: EventType.TOOL_CALLED,
    ToolFinished: EventType.TOOL_RESULT,
    Card: EventType.SHOW_CARD,
}


@dataclass(frozen=True, slots=True)
class _Agent:
    harness: Harness
    map_turn: Callable[[AgentRequest], Turn]

    async def astream(self, request: AgentRequest) -> AsyncIterator[AgentChunk]:
        async with aclosing(self.harness.astream(self.map_turn(request))) as events:
            async for event in events:
                data = event.model_dump(mode="json")
                if isinstance(event, Result):
                    data["effects"] = [{"type": EventType.SHOW_CARD.value, "data": card} for card in data.pop("cards")]
                    yield AgentChunk(EventType.MESSAGE_COMPLETED.value, data)
                    # The supervisor consumes this chunk without publishing it.
                    yield AgentChunk(EventType.MESSAGE_COMPLETED.value, {}, final=True, output=data)
                else:
                    yield AgentChunk(_DISPLAY[type(event)].value, data)


def agent_factory(harness: Harness, *, map_turn: Callable[[AgentRequest], Turn] = to_turn) -> AgentFactory:
    """Register the shared compiled graph with sluice.create_app(agent_factories=...)."""
    agent = _Agent(harness, map_turn)
    return lambda: agent
