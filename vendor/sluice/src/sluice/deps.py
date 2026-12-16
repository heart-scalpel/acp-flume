import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from types import MappingProxyType
from typing import Any, cast

from fastapi import FastAPI, Request, status

from sluice.agent_protocol import (
    AgentFactory,
    GatewayRuntime,
    RuntimeBuilder,
)
from sluice.authn import StaticBearerAuthenticator
from sluice.concurrency import AgentConcurrency
from sluice.config import AppConfig
from sluice.config.nacos import NacosConfigClient, NacosConfiguration
from sluice.config_reload import (
    ConfigReloader,
    RuntimeGenerationManager,
    RuntimeLease,
    fixed_runtime_builder,
)
from sluice.core.config import Settings
from sluice.core.errors import GatewayError
from sluice.core.observability import RunTelemetry
from sluice.persistence.engine import create_engine_from_config, create_session_factory
from sluice.persistence.mode_gate import deployment_gate
from sluice.persistence.repositories import SqlAlchemyRunRepository
from sluice.persistence.schema import DatabaseUnavailableError, SchemaNotCurrentError, require_current_schema
from sluice.readiness import GatewayReadiness
from sluice.runs import RunManager
from sluice.runs.store import RunStore
from sluice.streaming import StreamBridge, make_stream_bridge


@asynccontextmanager
async def gateway_runtime(
    app: FastAPI,
    settings: Settings,
    startup_config: AppConfig,
    *,
    config_source: NacosConfigClient | None = None,
    config_snapshot: NacosConfiguration | None = None,
    agent_factories: Mapping[str, AgentFactory] | None = None,
    runtime_builder: RuntimeBuilder | None = None,
) -> AsyncIterator[None]:
    """Bootstrap and tear down the process-scoped Gateway runtime dependencies."""

    async with (
        deployment_gate(startup_config.database) as gate,
        _configured_agents(
            app, settings, startup_config, config_source, config_snapshot,
            factories=agent_factories, runtime_builder=runtime_builder,
        ) as runtime_manager,
    ):
        resolved_gateway_runtime = runtime_manager.current_bundle
        event_recorder = resolved_gateway_runtime.event_recorder
        database_engine = create_engine_from_config(startup_config.database)
        session_factory = create_session_factory(database_engine)
        run_store = SqlAlchemyRunRepository(session_factory, ownership_config=startup_config.run_ownership)
        run_manager = RunManager(run_store)
        service_authenticator = None
        if settings.platform_auth_mode == "static_bearer":
            current_token = settings.platform_auth_token_current
            if current_token is None:  # Settings validation owns the public error.
                raise RuntimeError("static bearer authentication is missing its current token")
            service_authenticator = StaticBearerAuthenticator(
                current_token=current_token,
                previous_token=settings.platform_auth_token_previous,
            )

        try:
            async with make_stream_bridge(startup_config, settings) as stream_bridge:
                app.state.settings = settings
                app.state.app_config = startup_config
                app.state.gateway_runtime = resolved_gateway_runtime
                app.state.runtime_manager = runtime_manager
                app.state.event_recorder = event_recorder
                app.state.service_authenticator = service_authenticator
                app.state.database_engine = database_engine
                app.state.database_session_factory = session_factory
                app.state.run_store = run_store
                app.state.run_manager = run_manager
                app.state.stream_bridge = stream_bridge
                app.state.agent_concurrency = AgentConcurrency()
                readiness = GatewayReadiness(database_engine, stream_bridge)
                app.state.readiness = readiness

                try:
                    try:
                        async with asyncio.timeout(10):
                            async with database_engine.connect() as connection:
                                await require_current_schema(connection)
                    except SchemaNotCurrentError:
                        raise
                    except Exception as error:
                        raise DatabaseUnavailableError(error) from None
                    await run_manager.start_coordination(
                        stream_bridge, gate=gate, readiness=readiness,
                        cleanup_delay=startup_config.stream_bridge.cleanup_delay_seconds,
                        stream_ttl_seconds=startup_config.stream_bridge.stream_ttl_seconds,
                    )
                    readiness.accepting = run_manager.accepting
                    reloader = getattr(app.state, "config_reloader", None)
                    if reloader is not None:
                        reloader.start_watch()
                    yield
                finally:
                    readiness.accepting = False
                    reloader = getattr(app.state, "config_reloader", None)
                    if reloader is not None:
                        await reloader.stop_watch()
                    await run_manager.shutdown(settings.shutdown_timeout_seconds)
                    await run_manager.stop_coordination()
        finally:
            await database_engine.dispose()



@asynccontextmanager
async def _configured_agents(
    app: FastAPI,
    settings: Settings,
    config: AppConfig,
    source: NacosConfigClient | None,
    snapshot: NacosConfiguration | None,
    *,
    factories: Mapping[str, AgentFactory] | None = None,
    runtime_builder: RuntimeBuilder | None = None,
) -> AsyncIterator[RuntimeGenerationManager]:
    if factories is not None and runtime_builder is not None:
        raise ValueError("agent_factories and runtime_builder are mutually exclusive")
    builder = runtime_builder or fixed_runtime_builder(factories or {})
    runtime_manager = RuntimeGenerationManager(builder)
    reloader: ConfigReloader | None = None
    try:
        if source is not None:
            if snapshot is None:
                raise RuntimeError("Initial Nacos configuration is required")
            reloader = ConfigReloader(app, source, runtime_manager)
            if not await reloader.apply_configuration(snapshot):
                raise RuntimeError("Initial Nacos configuration could not build runtime")
            app.state.config_reloader = reloader
        else:
            snapshot = NacosConfiguration(
                app=config,
                settings=settings,
                environment=MappingProxyType({}),
                revision="local",
            )
            await runtime_manager.start(snapshot)
            app.state.config_snapshot = snapshot
        yield runtime_manager
    finally:
        if reloader is not None:
            await reloader.stop_watch()
            app.state.config_reloader = None
        await runtime_manager.close()


def _require(request: Request, attribute: str, label: str) -> Any:
    value = getattr(request.app.state, attribute, None)
    if value is None:
        raise GatewayError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "GATEWAY_UNAVAILABLE",
            f"{label} is not initialized",
        )
    return value


def get_settings(request: Request) -> Settings:
    return cast(Settings, _require(request, "settings", "Settings"))


def get_app_config(request: Request) -> AppConfig:
    return cast(AppConfig, _require(request, "app_config", "AppConfig"))


def get_gateway_runtime(request: Request) -> GatewayRuntime:
    return cast(GatewayRuntime, _require(request, "gateway_runtime", "Agents runtime"))


def get_runtime_manager(request: Request) -> RuntimeGenerationManager:
    return cast(RuntimeGenerationManager, _require(request, "runtime_manager", "Runtime manager"))


async def acquire_runtime(request: Request) -> RuntimeLease:
    return await get_runtime_manager(request).acquire()


def get_agent_concurrency(request: Request) -> AgentConcurrency:
    return cast(AgentConcurrency, _require(request, "agent_concurrency", "Agent concurrency"))


def get_event_recorder(request: Request) -> RunTelemetry:
    return cast(RunTelemetry, _require(request, "event_recorder", "Event recorder"))


def get_service_authenticator(request: Request) -> StaticBearerAuthenticator:
    return cast(
        StaticBearerAuthenticator,
        _require(request, "service_authenticator", "Service authenticator"),
    )


def get_run_store(request: Request) -> RunStore:
    return cast(RunStore, _require(request, "run_store", "RunStore"))


def get_run_manager(request: Request) -> RunManager:
    return cast(RunManager, _require(request, "run_manager", "RunManager"))


def get_stream_bridge(request: Request) -> StreamBridge:
    return cast(StreamBridge, _require(request, "stream_bridge", "StreamBridge"))


def get_readiness(request: Request) -> GatewayReadiness:
    return cast(GatewayReadiness, _require(request, "readiness", "Readiness"))
