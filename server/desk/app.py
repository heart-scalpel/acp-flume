"""Loopback-only companion to the Sluice gateway. No browser-controlled commands or paths."""

import logging
import re
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sluice import load_app_config
from sluice.core.config import get_settings
from starlette.middleware.base import RequestResponseEndpoint

from acp_flume.acp import AgentName
from server.config import Options

from .codex import Codex
from .models import (
    READY,
    Agent,
    Ask,
    Exchange,
    Failure,
    HarnessCatalog,
    HostCommand,
    Id,
    Note,
    OpenTopic,
    Problem,
    Return,
    Session,
    SetArchive,
    SetLevel,
    Threads,
    Topic,
    Workspace,
)
from .service import Desk
from .store import Store

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]


def _failure(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(Failure(code=code, message=message).model_dump(), status_code=status)


async def local_only(request: Request, call_next: RequestResponseEndpoint) -> Response:
    host = request.headers.get("host", "")
    origin = request.headers.get("origin")
    api = request.url.path.startswith("/api/")
    if (
        not request.client
        or (request.app.state.linked is None and request.client.host not in ("127.0.0.1", "::1"))
        or not re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?", host)
        or (origin is not None and origin != f"http://{host}")
        or (api and request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"))
    ):
        return _failure(403, "not_local", "仅允许本机同源访问。")
    if api and request.url.path not in ("/api/ready", "/api/events") and request.headers.get("x-flume-client") != "1":
        return _failure(403, "missing_client", "请使用 Flume 客户端。")
    linked = request.app.state.linked
    if (
        linked is not None
        and (request.method == "POST" or request.url.path in ("/api/ready", "/api/threads"))
        and request.url.path != "/api/archive"
        and not linked()
    ):
        return _failure(503, "bridge_offline", "本机连接程序未就绪，请运行 make docker-up。")
    if request.method == "POST":
        size = request.headers.get("content-length", "")
        if not size.isdigit() or len(size) > 6 or int(size) > 128_000:
            return _failure(413, "body_size", "请求过大或未指定长度。")
        if int(size) and request.headers.get("content-type", "").split(";")[0] != "application/json":
            return _failure(415, "content_type", "请发送 JSON。")
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    return response


def build_app(
    options: Options, concurrency: dict[str, int], database: Path, codex: Codex, *, listen: bool = False
) -> FastAPI:
    @asynccontextmanager
    async def local() -> AsyncIterator[Desk]:
        desk = Desk.local(options, concurrency, Store(database), codex)
        try:
            async with codex.projects.listen() if listen else nullcontext():
                yield desk
        finally:
            await desk.close()

    return workspace_app(local)


def workspace_app(
    open_desk: Callable[[], AbstractAsyncContextManager[Desk]], *, linked: Callable[[], bool] | None = None
) -> FastAPI:
    desk: Desk

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        nonlocal desk
        async with open_desk() as desk:
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # A published container sees Docker's NAT address. Host and same-origin checks still apply.
    app.state.linked = linked
    app.middleware("http")(local_only)

    @app.exception_handler(Problem)
    async def problem(_: Request, exc: Problem) -> JSONResponse:
        return JSONResponse(exc.failure.model_dump(), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        logger.info("Invalid Flume request fields=%s", len(exc.errors()))
        return _failure(422, "invalid_request", "请检查问题、上下文长度和会话编号。")

    @app.exception_handler(sqlite3.Error)
    async def storage_error(_: Request, exc: sqlite3.Error) -> JSONResponse:
        logger.error("Local workspace storage error=%s", type(exc).__name__)
        return _failure(503, "storage", "无法访问本机会话记录，请检查磁盘后重试。")

    @app.get("/api/ready")
    async def ready() -> dict[str, str | int]:
        return READY

    @app.get("/api/workspace")
    async def workspace(thread: Id | None = None) -> Workspace:
        return desk.workspace(thread)

    @app.get("/api/archive")
    async def archive() -> Workspace:
        return desk.workspace(None, archived=True)

    @app.post("/api/archive")
    async def set_archive(request: SetArchive) -> Workspace:
        return desk.set_archive(request)

    @app.get("/api/harnesses/{agent}")
    async def harness(agent: AgentName, refresh: bool = False) -> HarnessCatalog:
        return await desk.catalog(agent, refresh=refresh)

    @app.post("/api/harnesses/{agent}")
    async def set_level(agent: AgentName, request: SetLevel) -> Agent:
        return desk.set_level(agent, request)

    @app.get("/api/events")
    async def events() -> StreamingResponse:
        return StreamingResponse(desk.events(linked), media_type="text/event-stream")

    @app.get("/api/sessions/{session_id}")
    async def session(session_id: Id) -> Session:
        return desk.session(session_id)

    @app.post("/api/topics", status_code=202)
    async def discuss(request: OpenTopic) -> Topic:
        return desk.discussions.start(request)

    @app.get("/api/topics/{key}")
    async def topic(key: Id) -> Topic:
        return desk.discussions.room(key).view()

    @app.post("/api/topics/{key}/posts", status_code=202)
    async def post(key: Id, request: Note) -> Topic:
        return desk.discussions.room(key).post(request)

    @app.post("/api/topics/{key}/retry", status_code=202)
    async def retry(key: Id) -> Topic:
        return desk.discussions.room(key).retry()

    @app.post("/api/topics/{key}/host", status_code=202)
    async def host(key: Id, request: HostCommand) -> Topic:
        return desk.discussions.room(key).control(request)

    @app.post("/api/turns", status_code=202)
    async def ask(request: Ask) -> Exchange:
        return desk.ask(request)

    @app.get("/api/turns/{key}")
    async def result(key: Id, wait: bool = False) -> Exchange:
        return await desk.result(key, wait)

    @app.post("/api/turns/{key}/cancel")
    async def cancel(key: Id) -> Exchange:
        return await desk.cancel(key)

    @app.post("/api/turns/{key}/receive")
    async def receive(key: Id) -> Exchange:
        return desk.receive(key)

    @app.post("/api/turns/{key}/deliver", status_code=202)
    async def deliver(key: Id, request: Return) -> Exchange:
        return desk.transfer(key, request)

    @app.get("/api/threads")
    async def threads(
        q: Annotated[str, Query(max_length=100)] = "",
        cursor: Annotated[str | None, Query(min_length=1, max_length=2048)] = None,
    ) -> Threads:
        return await desk.codex.list_threads(q.strip(), cursor)

    assets = ROOT / "web/dist"
    if (assets / "index.html").is_file():
        app.mount("/", StaticFiles(directory=assets, html=True))
    return app


def create_app(database: Path, port: int) -> FastAPI:
    settings = get_settings()
    config = load_app_config(settings.app_config_path)
    options = Options.parse(config, settings)
    concurrency = {a.name: a.max_concurrency or 1 for a in config.agents if a.enabled}
    enabled = {k: v for k, v in options.acp_agents.items() if k in concurrency}
    return build_app(
        options.model_copy(update={"acp_agents": enabled}), concurrency, database, Codex(port=port), listen=True
    )
