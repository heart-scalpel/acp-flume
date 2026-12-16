from collections.abc import AsyncIterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import Response

from sluice.agent_protocol import AgentFactory, RuntimeBuilder
from sluice.authn.middleware import PlatformAuthenticationMiddleware
from sluice.config import load_app_config
from sluice.config.nacos import NacosConfigClient, NacosSettings, parse_nacos_config
from sluice.core.config import Settings, get_settings
from sluice.core.errors import GatewayError
from sluice.core.logging import configure_logging
from sluice.deps import gateway_runtime
from sluice.request_timing import RunRequestTimingMiddleware
from sluice.routers import health_router, runs_router, sessions_router

# Framework errors that never pass through a GatewayError raise site.
_FALLBACK_BIZ_CODES = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}


def _disable_api_docs(app: FastAPI) -> None:
    """Drop the OpenAPI schema and docs routes FastAPI registered at construction.

    Runs at lifespan startup, before any request, because a Nacos deployment
    learns its environment only there.
    """

    paths = {app.openapi_url, app.docs_url, app.redoc_url, app.swagger_ui_oauth2_redirect_url} - {None}
    app.router.routes[:] = [route for route in app.router.routes if getattr(route, "path", None) not in paths]
    app.openapi_url = app.docs_url = app.redoc_url = app.swagger_ui_oauth2_redirect_url = None


def create_app(
    settings: Settings | None = None,
    *,
    agent_factories: Mapping[str, AgentFactory] | None = None,
    runtime_builder: RuntimeBuilder | None = None,
) -> FastAPI:
    """Create the Gateway application.

    Agent factories are an optional injection point owned by the deployment.
    No business Agent implementation is imported by this package.
    """

    if agent_factories is not None and runtime_builder is not None:
        raise ValueError("agent_factories and runtime_builder are mutually exclusive")
    nacos = NacosSettings()
    local_settings = (settings or get_settings()) if not nacos.enabled else None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            source = None
            configuration = None
            if nacos.enabled:
                client = await stack.enter_async_context(httpx.AsyncClient(
                    timeout=nacos.timeout_seconds, follow_redirects=False,
                ))
                source = NacosConfigClient(nacos, client)
                document = await source.fetch_initial()
                configuration = parse_nacos_config(
                    document.content,
                    extra_documents=document.extra_documents,
                    revision=document.revision,
                )
                resolved_settings = configuration.settings
                startup_config = configuration.app
            else:
                resolved_settings = local_settings
                startup_config = load_app_config(resolved_settings.app_config_path)
            configure_logging(startup_config.logging.level)
            app.title = resolved_settings.app_name
            if not resolved_settings.is_development:
                _disable_api_docs(app)
            async with gateway_runtime(
                app,
                resolved_settings,
                startup_config,
                config_source=source,
                config_snapshot=configuration,
                agent_factories=agent_factories,
                runtime_builder=runtime_builder,
            ):
                yield

    app = FastAPI(
        title=local_settings.app_name if local_settings else "Agent Gateway",
        lifespan=lifespan,
    )
    _register_error_handlers(app)
    app.include_router(health_router)
    app.include_router(runs_router)
    app.include_router(sessions_router)
    if nacos.enabled or (local_settings and local_settings.platform_auth_mode == "static_bearer"):
        app.add_middleware(PlatformAuthenticationMiddleware)
    # Added last so timing starts before authentication and request-body parsing.
    app.add_middleware(RunRequestTimingMiddleware)
    return app


def _register_error_handlers(app: FastAPI) -> None:
    """Render every error response in the Gateway error envelope."""

    @app.exception_handler(GatewayError)
    async def gateway_error(_request: Request, exc: GatewayError) -> Response:
        return exc.to_response()

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException) -> Response:
        return GatewayError(
            exc.status_code,
            _FALLBACK_BIZ_CODES.get(exc.status_code, "HTTP_ERROR"),
            str(exc.detail),
            detail=exc.detail,
            headers=exc.headers,
        ).to_response()

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError) -> Response:
        errors = jsonable_encoder(exc.errors())
        return GatewayError(
            422,
            "INVALID_REQUEST",
            "Request validation failed",
            detail=errors,
            details=errors,
        ).to_response()

    @app.exception_handler(Exception)
    async def unexpected_error(_request: Request, exc: Exception) -> Response:
        error = GatewayError(500, "INTERNAL_ERROR", "Internal Server Error")
        error.__cause__ = exc
        return error.to_response()
