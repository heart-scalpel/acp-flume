"""Run the evidence example against two loopback services."""

import argparse
import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from langchain_openai import ChatOpenAI
from openai import OpenAIError
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, SecretStr, ValidationError

from acp_flume import ModelError, Result
from examples.insights import Selection, researcher


class Local(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    project: PositiveInt
    model: str = Field(min_length=1)
    model_port: int = Field(ge=1, le=65535)
    workspace_port: int = Field(ge=1, le=65535)
    token: SecretStr = Field(min_length=1)


@asynccontextmanager
async def local_services(local: Local) -> AsyncIterator[tuple[ChatOpenAI, httpx.AsyncClient]]:
    model = ChatOpenAI(
        model=local.model,
        base_url=f"http://127.0.0.1:{local.model_port}/v1",
        api_key=SecretStr("local"),
        temperature=0,
        max_retries=0,
        timeout=120,
    )
    async with (
        model.root_async_client,
        httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{local.workspace_port}",
            headers={"Authorization": f"Bearer {local.token.get_secret_value()}"},
            trust_env=False,
            timeout=15,
        ) as client,
    ):
        yield model, client


async def ask(local: Local, selection: Selection, query: str) -> Result:
    async with local_services(local) as (model, client):
        agent = researcher(model, client, local.project, selection=selection)
        return await agent.ainvoke(query)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query")
    parser.add_argument("--project", type=int, required=True)
    parser.add_argument("--model", default="local")
    parser.add_argument("--model-port", type=int, default=8000)
    parser.add_argument("--workspace-port", type=int, default=8789)
    parser.add_argument("--issue", default="")
    parser.add_argument("--page", type=int, default=1)
    parser.add_argument("--q", default="")
    parser.add_argument("--recent", action="store_true")
    args = parser.parse_args()
    if not (token := os.getenv("INSIGHTS_TOKEN")):
        parser.error("Set INSIGHTS_TOKEN to the local workspace token")
    try:
        local = Local(
            project=args.project,
            model=args.model,
            model_port=args.model_port,
            workspace_port=args.workspace_port,
            token=SecretStr(token),
        )
        selection = Selection(q=args.q, issue=args.issue, page=args.page, recent=args.recent)
        result = asyncio.run(ask(local, selection, args.query))
    except httpx.HTTPStatusError as exc:
        parser.error(f"Workspace returned HTTP {exc.response.status_code}")
    except (httpx.TransportError, OpenAIError) as exc:
        parser.error(f"Check the workspace and model endpoints ({type(exc).__name__})")
    except (ModelError, ValidationError) as exc:
        parser.error(str(exc))
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
