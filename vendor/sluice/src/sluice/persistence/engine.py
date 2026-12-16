import json
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from sluice.config import DatabaseConfig


def create_engine(
    database_url: str,
    *,
    echo: bool = False,
    pool_size: int = 5,
    pool_recycle_seconds: int = 300,
    max_overflow: int = 5,
    pool_timeout_seconds: float = 10,
    connect_timeout_seconds: float = 10,
    command_timeout_seconds: float = 30,
    isolation_level: str | None = None,
) -> AsyncEngine:
    engine_options: dict[str, Any] = {
        "echo": echo,
        "hide_parameters": True,
        "json_serializer": _serialize_json,
    }
    if isolation_level is not None:
        engine_options["isolation_level"] = isolation_level
    if database_url.startswith(("postgresql", "postgres")):
        engine_options.update(
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_timeout=pool_timeout_seconds,
            pool_recycle=pool_recycle_seconds,
            connect_args={"timeout": connect_timeout_seconds, "command_timeout": command_timeout_seconds},
        )
    return create_async_engine(database_url, **engine_options)


def create_engine_from_config(config: DatabaseConfig) -> AsyncEngine:
    """Build the runtime engine.

    Every statement commits by itself: a Run operation is one statement and one
    round trip, with no BEGIN or COMMIT. Each connection carries server-side
    lock and statement budgets. Migrations use ``create_engine`` and get neither.
    """

    engine = create_engine(
        config.sqlalchemy_url,
        echo=config.echo_sql,
        pool_size=config.pool_size,
        pool_recycle_seconds=config.pool_recycle_seconds,
        max_overflow=config.max_overflow,
        pool_timeout_seconds=config.pool_timeout_seconds,
        connect_timeout_seconds=config.connect_timeout_seconds,
        command_timeout_seconds=config.command_timeout_seconds,
        isolation_level="AUTOCOMMIT",
    )

    # Only validated integer milliseconds reach SET. One round trip per new connection.
    budgets = (
        f"SET lock_timeout = {round(config.lock_timeout_seconds * 1000)}; "
        f"SET statement_timeout = {round(config.statement_timeout_seconds * 1000)}"
    )

    @event.listens_for(engine.sync_engine, "connect")
    def set_statement_budgets(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.run_async(lambda connection: connection.execute(budgets))

    return engine


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


def _serialize_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)
