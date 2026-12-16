import asyncio
from logging.config import fileConfig

from alembic import context
from sluice.persistence import models  # noqa: F401
from sluice.persistence.base import Base
from sluice.persistence.engine import create_engine
from sqlalchemy import text

config = context.config
if config.config_file_name is not None and config.attributes.get("connection") is None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata
# Stable application-scoped migration lock; unrelated to Run execution locks.
MIGRATION_LOCK_KEY = 0x434F5A594D4947


def do_run_migrations(connection) -> None:
    def include_object(obj, name, type_, reflected, compare_to):
        return True
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_object=include_object,
        version_table="sluice_alembic_version",
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    database_url = config.attributes.get("database_url") or config.get_main_option("sqlalchemy.url")
    if not database_url:
        from sluice.config import load_app_config
        from sluice.core.config import get_settings

        database_url = load_app_config(get_settings().app_config_path).database.sqlalchemy_url
    engine = create_engine(database_url)
    try:
        async with engine.connect() as connection:
            if database_url.startswith(("postgresql", "postgres")):
                async with asyncio.timeout(30):
                    while not await connection.scalar(
                        text("SELECT pg_try_advisory_lock(:key)"), {"key": MIGRATION_LOCK_KEY}
                    ):
                        await connection.rollback()
                        await asyncio.sleep(0.1)
                # Session lock survives commits and covers the entire upgrade.
                await connection.commit()
            await connection.run_sync(do_run_migrations)
    except Exception:
        raise
    finally:
        # Disposing closes the dedicated migration session and releases its lock.
        await engine.dispose()


if context.is_offline_mode():
    database_url = config.attributes.get("database_url") or config.get_main_option("sqlalchemy.url")
    if not database_url:
        from sluice.config import load_app_config
        from sluice.core.config import get_settings

        database_url = load_app_config(get_settings().app_config_path).database.sqlalchemy_url
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        version_table="sluice_alembic_version",
    )
    with context.begin_transaction():
        context.run_migrations()
elif config.attributes.get("connection") is not None:
    do_run_migrations(config.attributes["connection"])
else:
    asyncio.run(run_migrations_online())
