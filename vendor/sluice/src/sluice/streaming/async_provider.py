import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sluice.config import AppConfig
from sluice.core.config import Settings
from sluice.streaming.base import StreamBridge
from sluice.streaming.redis import RedisStreamBridge

logger = logging.getLogger(__name__)


@asynccontextmanager
async def make_stream_bridge(
    app_config: AppConfig,
    settings: Settings,
) -> AsyncIterator[StreamBridge]:
    """Build and own the configured process-scoped StreamBridge."""

    config = app_config.stream_bridge
    redis_url = settings.stream_bridge_redis_url
    if redis_url is None or not redis_url.get_secret_value().strip():
        raise RuntimeError(
            "Redis StreamBridge requires SLUICE_STREAM_BRIDGE_REDIS_URL"
        )
    bridge: StreamBridge = RedisStreamBridge(
        redis_url=redis_url.get_secret_value(),
        queue_maxsize=config.queue_maxsize,
        command_pool_max_connections=config.command_pool_max_connections,
        command_pool_wait_seconds=config.command_pool_wait_seconds,
        subscription_pool_max_connections=config.subscription_pool_max_connections,
        subscription_pool_wait_seconds=config.subscription_pool_wait_seconds,
        stream_ttl_seconds=config.stream_ttl_seconds,
    )
    logger.info(
        "Stream bridge initialized: redis "
        "(queue_maxsize=%d, command_pool=%d, subscription_pool=%d, stream_ttl_seconds=%d)",
        config.queue_maxsize,
        config.command_pool_max_connections,
        config.subscription_pool_max_connections,
        config.stream_ttl_seconds,
    )

    try:
        yield bridge
    finally:
        await bridge.close()
