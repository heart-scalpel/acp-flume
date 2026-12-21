"""Sluice owns HTTP, run persistence and SSE. The desktop executes enabled direct ACP routes."""

import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from langchain_core.tools import ToolException
from pydantic import TypeAdapter
from sluice import ConfigSnapshot, EventRecorder, RuntimeBundle, create_app
from sluice.migrations import upgrade
from starlette.middleware.base import RequestResponseEndpoint

from acp_flume.sluice import agent_factory
from server.delegation import DirectStream
from server.desk.models import Problem

from .bridge import Bridge
from .config import PublicConfig
from .protocol import Direct


class RemoteAgent(DirectStream):
    tool_name = "invoke_acp_agent"

    def __init__(self, bridge: Bridge, name: str) -> None:
        self.bridge = bridge
        self.name = name

    async def invoke(self, prompt: str) -> str:
        try:
            return await self.bridge.call(Direct(agent=self.name, question=prompt), TypeAdapter(str))
        except Problem as exc:
            raise ToolException(exc.failure.message) from exc


def gateway(spec: PublicConfig) -> FastAPI:
    bridge = Bridge(spec.hello("gateway"), acp_timeout=spec.acp_timeout)

    @asynccontextmanager
    async def runtime(snapshot: ConfigSnapshot) -> AsyncIterator[RuntimeBundle]:
        factories = {a.name: agent_factory(RemoteAgent(bridge, a.name)) for a in snapshot.app.agents}
        async with bridge.listen():
            yield RuntimeBundle(factories=factories, event_recorder=EventRecorder())

    app = create_app(runtime_builder=runtime)

    @app.middleware("http")
    async def local(request: Request, call_next: RequestResponseEndpoint) -> Response:
        host = request.headers.get("host", "")
        if (
            not re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?", host)
            or request.headers.get("origin") not in (None, f"http://{host}")
            or request.headers.get("sec-fetch-site") not in (None, "same-origin", "none")
        ):
            return JSONResponse({"code": "not_local"}, status_code=403)
        if not bridge.ready.is_set() and (request.url.path == "/ready" or request.method == "POST"):
            return JSONResponse({"code": "bridge_offline"}, status_code=503)
        return await call_next(request)

    return app


if __name__ == "__main__":
    spec = PublicConfig.read()
    password = quote(os.environ.pop("FLUME_POSTGRES_PASSWORD"), safe="")
    os.environ["FLUME_DATABASE_URL"] = f"postgresql+asyncpg://flume:{password}@postgres:5432/flume"
    Path(os.environ["SLUICE_APP_CONFIG_PATH"]).write_text(spec.sluice())
    upgrade()
    uvicorn.run(gateway(spec), host="0.0.0.0", port=2027, proxy_headers=False, access_log=False)
