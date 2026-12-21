"""Retain native ACP state while active and reconstruct a bounded window on a cold start."""

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from weakref import WeakValueDictionary

from langchain_core.tools import ToolException

from acp_flume.acp import MAX_PROMPT_CHARS, ACPConversation, ACPFailure, open_conversation
from acp_flume.activity import ACPTimeout, working
from server.config import Options

from .levels import configure, confirm, inspect_levels, reported
from .models import Exchange, HarnessCatalog, ModelState, Preset, Problem, ProjectTask
from .ports import ModelReporter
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
    preset: Preset | None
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
    async def _slot(
        self, agent: str, task: ProjectTask | None
    ) -> AsyncIterator[tuple[NativeRun | None, Callable[[], None]]]:
        run = self.projects.take(task, agent) if task else None
        maximum = self.options.limits.tool_timeout
        window = self.options.acp_agents[agent].timeout_seconds
        # Only project launches can share a writable directory. Never reuse a
        # project process (or its remembered approvals) for an unscoped request.
        async with AsyncExitStack() as stack:
            try:
                async with asyncio.timeout(min(window, maximum)):
                    if run:
                        await stack.enter_async_context(self.locks.setdefault(run.task.project, asyncio.Lock()))
                        stack.callback(run.cancel_prompts)
                    await stack.enter_async_context(self.slots[agent])
                    await stack.enter_async_context(self.capacity)
            except TimeoutError:
                raise ACPTimeout("queue") from None
            async with working(window, maximum=maximum) as progress:
                yield run, progress

    async def inspect(self, agent: str) -> HarnessCatalog:
        return await inspect_levels(agent, self.options.acp_agents[agent])

    @asynccontextmanager
    async def _open(self, agent: str, run: NativeRun | None, preset: Preset | None) -> AsyncIterator[ACPConversation]:
        spec = configure(agent, self.options.acp_agents[agent], preset)
        session = open_conversation(
            run.toolchain.configure(spec) if run else spec,
            max_chars=self.options.limits.max_tool_chars,
            project=run.directory if run else None,
        )
        async with AsyncExitStack() as stack:
            try:
                conversation = await stack.enter_async_context(session)
            except ACPFailure:
                raise
            except ToolException as exc:
                if not preset:
                    raise
                raise Problem(409, "level_unconfirmed", "无法确认该档位，未发送问题。请检查助手或恢复原生。") from exc
            yield conversation

    async def _prompt(
        self,
        agent: str,
        conversation: ACPConversation,
        run: NativeRun | None,
        preset: Preset | None,
        report: ModelReporter | None,
        text: str,
        on_text: Callable[[str], None],
        progress: Callable[[], None],
        *,
        limit: int = 16_000,
    ) -> str:
        def publish(state: ModelState) -> None:
            if run:
                run.actual = state
            if report:
                report(state)

        if run:
            run.mode = conversation.mode
        active = reported(agent, conversation.selectors)
        confirm(agent, active, preset)
        if active.model or active.reasoning_effort:
            publish(active)
        try:
            answer = await conversation.prompt(
                text, on_text=on_text, max_input_chars=limit, interaction=run, progress=progress
            )
        except ACPFailure as exc:
            if exc.reason == "permission" and run and run.permission_problem:
                raise run.permission_problem from exc
            raise
        final = reported(agent, conversation.selectors)
        if final != active:
            publish(final)
        return answer

    async def discuss(
        self,
        agent: str,
        text: str,
        on_text: Callable[[str], None],
        *,
        task: ProjectTask | None = None,
        preset: Preset | None = None,
        report: ModelReporter | None = None,
    ) -> str:
        # Independent agents share only the public record, never a private ACP session.
        async with (
            self._slot(agent, task) as (run, progress),
            self._open(agent, run, preset) as conversation,
        ):
            return await self._prompt(
                agent, conversation, run, preset, report, text, on_text, progress, limit=MAX_PROMPT_CHARS
            )

    async def run(
        self,
        agent: str,
        session: str,
        question: str,
        cold: str,
        on_text: Callable[[str], None],
        *,
        task: ProjectTask | None = None,
        preset: Preset | None = None,
        report: ModelReporter | None = None,
    ) -> str:
        key = f"{agent}:{session}"
        async with self._slot(agent, task) as (run, progress):
            # A different project or preset needs a fresh process. Never reconfigure
            # an in-flight conversation. Rebuild from successful exchanges only.
            project = (run.task.thread, run.task.project, run.toolchain) if run else None
            cached = self.idle.get(key)
            if cached and (
                cached.project != project
                or cached.preset != preset
                or (preset and reported(agent, cached.conversation.selectors).level != preset.level)
            ):
                self._expire(key)
            live = self.idle.pop(key, None)
            if live is None:
                question = cold
                stack = AsyncExitStack()
                conversation = await stack.enter_async_context(self._open(agent, run, preset))
                live = _Live(stack, conversation, project, preset)
            elif live.expiry:
                live.expiry.cancel()
            try:
                answer = await self._prompt(agent, live.conversation, run, preset, report, question, on_text, progress)
            except BaseException:
                await live.stack.aclose()
                raise
            live.expiry = asyncio.get_running_loop().call_later(600, self._expire, key)
            self.idle[key] = live
            if len(self.idle) > 6:
                self._expire(next(iter(self.idle)))
            return answer
