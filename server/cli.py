"""Inspect or invoke one configured ACP agent without a routing model or a running gateway."""

import argparse
import asyncio
import json

from langchain_core.tools import ToolException
from sluice import load_app_config
from sluice.config.loader import AppConfigLoadError
from sluice.core.config import get_settings

from acp_flume.acp import ACPFailure, list_models
from server.config import Options
from server.delegation import DirectAgent
from server.desk.failures import acp_problem


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("prompt", nargs="?")
    action.add_argument(
        "--list-models", action="store_true", help="Query live model and effort options without a prompt"
    )
    parser.add_argument("--model", help="Preview effort options for this model with --list-models")
    args = parser.parse_args()
    if args.model is not None and not args.list_models:
        parser.error("--model requires --list-models")
    try:
        settings = get_settings()
        options = Options.parse(load_app_config(settings.app_config_path), settings)
        if args.list_models:
            spec = options.acp_agents.get(args.agent)
            if spec is None:
                parser.error("Unknown ACP agent")
            choices = asyncio.run(list_models(spec, model=args.model))
            print(json.dumps({key: item.model_dump() for key, item in choices.items()}, ensure_ascii=False, indent=2))
        else:
            print(asyncio.run(DirectAgent(options, args.agent).invoke(args.prompt)))
    except (TimeoutError, ACPFailure) as exc:
        parser.error(acp_problem(exc).failure.message)
    except (AppConfigLoadError, ToolException, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
