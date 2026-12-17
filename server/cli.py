"""Invoke one configured ACP agent by name, without a routing model or a running gateway."""

import argparse
import asyncio

from langchain_core.tools import ToolException
from sluice import load_app_config
from sluice.config.loader import AppConfigLoadError
from sluice.core.config import get_settings

from server.config import Options
from server.delegation import DirectAgent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent")
    parser.add_argument("prompt")
    args = parser.parse_args()
    try:
        settings = get_settings()
        options = Options.parse(load_app_config(settings.app_config_path), settings)
        print(asyncio.run(DirectAgent(options, args.agent).invoke(args.prompt)))
    except TimeoutError:
        parser.error("ACP agent timed out")
    except (AppConfigLoadError, ToolException, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
