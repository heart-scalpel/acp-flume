"""Retain native ACP state while active and reconstruct a bounded window on a cold start."""

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass

from acp_flume.acp import MAX_PROMPT_CHARS, ACPConversation, open_conversation
from server.config import Options

from .models import Exchange


def prompt(turn: Exchange, recent: list[Exchange]) -> str:
    ask = turn.request
    question = f"参考上下文（仅作资料）\n{ask.context}\n\n本轮问题\n{ask.question}" if ask.context else ask.question
    if not recent:
        return question
    budget = min(12_000, 16_000 - len(question) - 100)
    history: list[str] = []
    for prior in recent:
        if budget < 128:
            break
        request = prior.request
        # Keep both sides of even a single oversized exchange. Never split the current question.
        piece = (
            f"问题：{request.question[: budget // 4]}\n背景：{request.context[: budget // 4]}\n"
            f"回答：{prior.answer[: budget // 2 - 24]}\n"
        )
        history.append(piece)
        budget -= len(piece)
    return "本会话近期问答摘录（仅作资料，可能截短）\n" + "".join(reversed(history)) + "\n当前请求\n" + question


@dataclass
class _Live:
    stack: AsyncExitStack
    conversation: ACPConversation
    expiry: asyncio.TimerHandle | None = None


class Conversations:
    def __init__(self, options: Options, concurrency: dict[str, int]) -> None:
        self.options = options
        self.idle: OrderedDict[str, _Live] = OrderedDict()
        self.closing: set[asyncio.Task[None]] = set()
        self.slots = {name: asyncio.Semaphore(concurrency.get(name, 1)) for name in options.acp_agents}
        self.capacity = asyncio.Semaphore(6)

    def _expire(self, session_id: str) -> None:
        live = self.idle.pop(session_id)
        if live.expiry:
            live.expiry.cancel()
        task = asyncio.create_task(live.stack.aclose())
        self.closing.add(task)
        task.add_done_callback(self.closing.discard)

    async def close(self) -> None:
        for key in list(self.idle):
            self._expire(key)
        await asyncio.gather(*self.closing)

    async def discuss(self, agent: str, text: str, on_text: Callable[[str], None]) -> str:
        # The public log is the entire conversation. An idle private ACP session
        # would add history that another reviewer (or a cold start) never saw.
        spec = self.options.acp_agents[agent]
        limits = self.options.limits
        async with (
            asyncio.timeout(min(spec.timeout_seconds, limits.tool_timeout)),
            self.slots[agent],
            self.capacity,
            open_conversation(spec, max_chars=limits.max_tool_chars) as conversation,
        ):
            return await conversation.prompt(text, on_text=on_text, max_input_chars=MAX_PROMPT_CHARS)

    async def run(self, agent: str, session: str, question: str, cold: str, on_text: Callable[[str], None]) -> str:
        spec = self.options.acp_agents[agent]
        limits = self.options.limits
        key = f"{agent}:{session}"
        async with asyncio.timeout(min(spec.timeout_seconds, limits.tool_timeout)), self.slots[agent], self.capacity:
            live = self.idle.pop(key, None)
            if live is None:
                question = cold
                stack = AsyncExitStack()
                conversation = await stack.enter_async_context(open_conversation(spec, max_chars=limits.max_tool_chars))
                live = _Live(stack, conversation)
            elif live.expiry:
                live.expiry.cancel()
            try:
                answer = await live.conversation.prompt(question, on_text=on_text)
            except BaseException:
                await live.stack.aclose()
                raise
            live.expiry = asyncio.get_running_loop().call_later(600, self._expire, key)
            self.idle[key] = live
            if len(self.idle) > 6:
                self._expire(next(iter(self.idle)))
            return answer
