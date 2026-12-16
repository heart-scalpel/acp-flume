"""Schema checks shared by startup, readiness and offline maintenance tools."""

from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import AsyncConnection

from sluice.migrations import migration_config


class SchemaNotCurrentError(RuntimeError):
    """The database is reachable but not at the packaged migration head."""


class DatabaseUnavailableError(RuntimeError):
    """The database could not be reached; only the error type is reported."""

    def __init__(self, error: BaseException) -> None:
        # Driver messages can carry connection details, so they are never formatted.
        super().__init__(
            f"Database unavailable ({type(error).__name__}); check DATABASE_URL, network access and credentials"
        )


async def require_current_schema(connection: AsyncConnection) -> None:
    expected = set(ScriptDirectory.from_config(migration_config()).get_heads())
    actual = await connection.run_sync(
        lambda c: set(
            MigrationContext.configure(c, opts={"version_table": "sluice_alembic_version"}).get_current_heads()
        )
    )
    if actual != expected:
        found = ", ".join(sorted(actual)) or "none"
        raise SchemaNotCurrentError(
            f"Database schema is not current (sluice_alembic_version: {found}; "
            f"expected {', '.join(sorted(expected))}). A new database needs `sluice-migrate upgrade`; "
            "an existing database whose tables already match revision 001 (for example one migrated from "
            "an earlier Gateway) needs `sluice-migrate stamp 001` after verifying the schema. "
            "Never run upgrade against existing tables."
        )
