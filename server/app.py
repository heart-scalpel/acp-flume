"""Assemble the service once per Sluice runtime, never per request."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI
from sluice import ConfigSnapshot, EventRecorder, RuntimeBundle
from sluice import create_app as create_gateway
from sluice.core.config import Settings

from acp_flume import Harness
from acp_flume.acp import build_invoke_acp_agent_tool
from acp_flume.sluice import agent_factory
from examples.insights import researcher

from .config import Options
from .delegation import DirectAgent, delegator


class Echo(BaseChatModel):
    """Exercise the real graph, stream and persistence without calling an external model."""

    @property
    def _llm_type(self) -> str:
        return "echo"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: object,
    ) -> ChatResult:
        answer = AIMessage(content=f"[echo] {messages[-1].text}")
        return ChatResult(generations=[ChatGeneration(message=answer)])


@asynccontextmanager
async def runtime(snapshot: ConfigSnapshot) -> AsyncIterator[RuntimeBundle]:
    options = Options.parse(snapshot.app, snapshot.settings)
    factories = {name: agent_factory(DirectAgent(options, name)) for name in options.direct_agents(snapshot.app)}
    spec = options.model
    if spec is None:
        yield RuntimeBundle(factories=factories, event_recorder=EventRecorder())
        return
    async with AsyncExitStack() as stack:
        model: BaseChatModel
        if spec == "echo":
            model = Echo()
        else:
            model = ChatOpenAI(
                model=spec.name,
                base_url=str(spec.base_url),
                api_key=spec.api_key,
                temperature=spec.temperature,
                timeout=spec.timeout_seconds,
                max_retries=0,
            )
            stack.enter_context(model.root_client)
            await stack.enter_async_context(model.root_async_client)

        agent = Harness(
            model,
            tools=[build_invoke_acp_agent_tool(options.acp_agents)] if options.acp_agents else [],
            system_prompt=options.system_prompt,
            limits=options.limits,
            stream_tokens=options.stream_tokens,
        )
        factories["default"] = agent_factory(agent)
        if snapshot.app.get_agent("acp"):
            factories["acp"] = agent_factory(delegator(model, options))
        if insights := options.insights:
            client = await stack.enter_async_context(insights.client())
            factories["insights"] = agent_factory(researcher(model, client, insights.project_id))
        yield RuntimeBundle(factories=factories, event_recorder=EventRecorder())


def create_app(settings: Settings | None = None) -> FastAPI:
    return create_gateway(settings, runtime_builder=runtime)
