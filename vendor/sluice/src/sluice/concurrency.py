"""Process-local admission limits for configured Agent routes."""

from __future__ import annotations


class AgentConcurrencyToken:
    """One admitted slot. Releasing it more than once is a no-op."""

    __slots__ = ("agent_name", "released")

    def __init__(self, agent_name: str) -> None:
        self.agent_name = agent_name
        self.released = False


class AgentConcurrency:
    """Count admitted Runs per Agent without waiting at the HTTP admission boundary.

    All methods are synchronous: the counters live on one event loop, so no
    await (and therefore no cancellation point) can separate a check from its
    update or a release from its bookkeeping.
    """

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}

    def try_acquire(self, agent_name: str, limit: int | None) -> AgentConcurrencyToken | None:
        if limit is None:
            return None
        active = self._counts.get(agent_name, 0)
        if active >= limit:
            return None
        self._counts[agent_name] = active + 1
        return AgentConcurrencyToken(agent_name)

    def release(self, token: AgentConcurrencyToken | None) -> None:
        if token is None or token.released:
            return
        token.released = True
        active = self._counts.get(token.agent_name, 0)
        if active <= 1:
            self._counts.pop(token.agent_name, None)
        else:
            self._counts[token.agent_name] = active - 1

    def active(self, agent_name: str) -> int:
        return self._counts.get(agent_name, 0)
