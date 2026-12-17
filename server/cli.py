"""Invoke one configured ACP agent by name, without a routing model or a running gateway."""

import argparse
import asyncio

from langchain_core.tools import ToolException
from sluice import load_app_config
from sluice.config.loader import AppConfigLoadError
from sluice.core.config import get_settings

from acp_flume.acp import build_invoke_acp_agent_tool
from server.config import Options


async def invoke(options: Options, agent: str, prompt: str) -> str:
    tool = build_invoke_acp_agent_tool(options.acp_agents, max_chars=options.limits.max_tool_chars)
    async with asyncio.timeout(options.limits.tool_timeout):
        result = await tool.ainvoke({"agent": agent, "prompt": prompt})
    if not isinstance(result, str):
        raise ToolException("Expected a text reply")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent")
    parser.add_argument("prompt")
    args = parser.parse_args()
    try:
        settings = get_settings()
        options = Options.parse(load_app_config(settings.app_config_path), settings)
        print(asyncio.run(invoke(options, args.agent, args.prompt)))
    except TimeoutError:
        parser.error("ACP agent timed out")
    except (AppConfigLoadError, ToolException, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
