"""Packaged Alembic entry points for embedded Gateway deployments."""

from __future__ import annotations

import argparse
from pathlib import Path

from alembic import command
from alembic.config import Config


def migration_config(database_url: str | None = None) -> Config:
    """Build an Alembic configuration without depending on repository files."""
    migrations_path = Path(__file__).with_name("persistence") / "migrations"
    config = Config()
    config.set_main_option("script_location", str(migrations_path))
    config.set_main_option("version_table", "sluice_alembic_version")
    if database_url:
        # Accept the same postgres:// and postgresql:// forms as the Gateway configuration.
        from sluice.config.database import DatabaseConfig

        database_url = DatabaseConfig(postgres_url=database_url).sqlalchemy_url
        config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
        config.attributes["database_url"] = database_url
    return config


def _default_database_url() -> str:
    """Read the configured database without requiring the full process settings."""
    import os

    from sluice.config import load_app_config
    from sluice.core.config import DEFAULT_APP_CONFIG_PATH

    path = (
        os.environ.get("SLUICE_APP_CONFIG_PATH")
        or DEFAULT_APP_CONFIG_PATH
    )
    return load_app_config(path).database.sqlalchemy_url


def upgrade(database_url: str | None = None, revision: str = "head") -> None:
    """Upgrade the Gateway schema to ``revision``."""
    url = database_url or _default_database_url()
    command.upgrade(migration_config(url), revision)


def current(database_url: str | None = None) -> None:
    url = database_url or _default_database_url()
    command.current(migration_config(url), verbose=True)


def check(database_url: str | None = None) -> None:
    url = database_url or _default_database_url()
    command.check(migration_config(url))


def stamp(database_url: str | None = None, revision: str = "head") -> None:
    url = database_url or _default_database_url()
    command.stamp(migration_config(url), revision)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sluice-migrate")
    parser.add_argument("command", choices=("upgrade", "current", "check", "stamp"))
    parser.add_argument("revision", nargs="?", default="head")
    parser.add_argument("--database-url", dest="database_url")
    args = parser.parse_args(argv)
    action = globals()[args.command]
    if args.command in {"upgrade", "stamp"}:
        action(args.database_url, args.revision)
    else:
        action(args.database_url)
    return 0


__all__ = ["check", "current", "main", "migration_config", "stamp", "upgrade"]
