"""Retain native ACP state while active and reconstruct a bounded window on a cold start."""

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from weakref import WeakValueDictionary

from acp_flume.acp import MAX_PROMPT_CHARS, ACPConversation, open_conversation
from server.config import Options

from .models import Exchange, ProjectTask
from .projects import NativeRun, Projects, Toolchain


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
    project: tuple[str, str, Toolchain] | None
    expiry: asyncio.TimerHandle | None = None


class Conversations:
    def __init__(self, options: Options, concurrency: dict[str, int], projects: Projects) -> None:
        self.projects = projects
        self.locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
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

    @asynccontextmanager
    async def _slot(self, agent: str, task: ProjectTask | None) -> AsyncIterator[NativeRun | None]:
        run = self.projects.take(task, agent) if task else None
        timeout = min(self.options.acp_agents[agent].timeout_seconds, self.options.limits.tool_timeout)
        # Only project launches can share a writable directory. Never reuse a
        # project process (or its remembered approvals) for an unscoped request.
        async with asyncio.timeout(timeout), AsyncExitStack() as stack:
            if run:
                await stack.enter_async_context(self.locks.setdefault(run.task.project, asyncio.Lock()))
                stack.callback(run.cancel_prompts)
            await stack.enter_async_context(self.slots[agent])
            await stack.enter_async_context(self.capacity)
            yield run

    def _open(self, agent: str, run: NativeRun | None) -> AbstractAsyncContextManager[ACPConversation]:
        spec = self.options.acp_agents[agent]
        return open_conversation(
            run.toolchain.configure(spec) if run else spec,
            max_chars=self.options.limits.max_tool_chars,
            project=run.directory if run else None,
        )

    async def discuss(
        self, agent: str, text: str, on_text: Callable[[str], None], *, task: ProjectTask | None = None
    ) -> str:
        # Independent agents share only the public record, never a private ACP session.
        async with (
            self._slot(agent, task) as run,
            self._open(agent, run) as conversation,
        ):
            if run:
                run.mode = conversation.mode
            return await conversation.prompt(text, on_text=on_text, max_input_chars=MAX_PROMPT_CHARS, interaction=run)

    async def run(
        self,
        agent: str,
        session: str,
        question: str,
        cold: str,
        on_text: Callable[[str], None],
        *,
        task: ProjectTask | None = None,
    ) -> str:
        key = f"{agent}:{session}"
        async with self._slot(agent, task) as run:
            # Switching between Web and Codex invalidates both the old privileges
            # and its cached history. Rebuild from the latest successful exchanges.
            project = (run.task.thread, run.task.project, run.toolchain) if run else None
            if key in self.idle and self.idle[key].project != project:
                self._expire(key)
            live = self.idle.pop(key, None)
            if live is None:
                question = cold
                stack = AsyncExitStack()
                conversation = await stack.enter_async_context(self._open(agent, run))
                live = _Live(stack, conversation, project)
            elif live.expiry:
                live.expiry.cancel()
            if run:
                run.mode = live.conversation.mode
            try:
                answer = await live.conversation.prompt(question, on_text=on_text, interaction=run)
            except BaseException:
                await live.stack.aclose()
                raise
            live.expiry = asyncio.get_running_loop().call_later(600, self._expire, key)
            self.idle[key] = live
            if len(self.idle) > 6:
                self._expire(next(iter(self.idle)))
            return answer
