"""Check local files before starting containers or applying migrations."""

import argparse
import os

from pydantic import RedisDsn
from sluice import load_app_config
from sluice.config.loader import AppConfigLoadError
from sluice.config.nacos import NacosSettings
from sluice.core.config import Settings, get_settings

from .config import Options


def _port(name: str) -> int:
    value = os.getenv(name, "")
    if not (value.isascii() and value.isdigit() and len(value) <= 5 and 1 <= int(value) <= 65535):
        raise ValueError(f"{name} must be a port between 1 and 65535")
    return int(value)


def check(settings: Settings, *, local: bool) -> str:
    if NacosSettings().enabled:
        raise ValueError("Set SLUICE_NACOS_ENABLED=false to use local config.yaml")
    app = load_app_config(settings.app_config_path)
    options = Options.parse(app, settings)
    redis = settings.stream_bridge_redis_url
    if not redis:
        raise ValueError("Missing SLUICE_STREAM_BRIDGE_REDIS_URL")
    try:
        RedisDsn(redis.get_secret_value())
    except ValueError:
        raise ValueError("Invalid SLUICE_STREAM_BRIDGE_REDIS_URL") from None
    port = _port("UVICORN_PORT")
    if local:
        # Never auto-migrate a different database via a shell override or edited YAML.
        pg_port, redis_port = _port("FLUME_POSTGRES_PORT"), _port("FLUME_REDIS_PORT")
        if len({pg_port, redis_port, port}) != 3:
            raise ValueError("API, PostgreSQL and Redis need distinct ports")
        password = os.getenv("FLUME_POSTGRES_PASSWORD")
        expected = f"postgresql+asyncpg://flume:{password}@127.0.0.1:{pg_port}/flume"
        if not password:
            raise ValueError("Set FLUME_POSTGRES_PASSWORD in .env before starting Compose")
        if app.database.sqlalchemy_url != expected:
            raise ValueError("make dev only migrates the Compose database. For your own database use make start")
        if redis.get_secret_value() != f"redis://127.0.0.1:{redis_port}/0":
            raise ValueError("make dev expects the Compose Redis. For your own Redis use make start")
    if options.model is None:
        mode = "ACP 直连"
    elif options.model == "echo":
        mode = "echo"
    else:
        mode = "Chat Completions"
    routes = ", ".join(agent.effective_route for agent in app.agents if agent.enabled)
    return f"配置有效  ·  {mode}  ·  {routes}  ·  http://127.0.0.1:{port}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", action="store_true")
    try:
        print(check(get_settings(), local=parser.parse_args().local))
    except (AppConfigLoadError, ValueError) as exc:
        parser.error(str(exc))
