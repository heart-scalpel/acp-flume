"""A dedicated PostgreSQL session holds a shared deployment lock for the process lifetime."""

import asyncio
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from sluice.config.database import DatabaseConfig
from sluice.persistence.schema import DatabaseUnavailableError


@asynccontextmanager
async def deployment_gate(config: DatabaseConfig):
    engine = create_async_engine(
        config.sqlalchemy_url, poolclass=NullPool, isolation_level="AUTOCOMMIT", hide_parameters=True,
        connect_args={"timeout": config.connect_timeout_seconds, "command_timeout": config.command_timeout_seconds},
    )
    try:
        try:
            connection = await engine.connect()
        except Exception as error:
            raise DatabaseUnavailableError(error) from None
        try:
            async with asyncio.timeout(5):
                acquired = await connection.scalar(text(
                    "SELECT pg_try_advisory_lock_shared("
                    "hashtextextended('sluice:deployment:' || current_schema(), 0))"
                ))
            if not acquired:
                raise RuntimeError("Deployment lock is held exclusively by another session")
            yield connection
        finally:
            await connection.close()
    finally:
        await engine.dispose()
