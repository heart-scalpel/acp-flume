import asyncio
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from sluice.streaming import StreamBridge

READINESS_TIMEOUT_SECONDS = 3.0


@dataclass(slots=True)
class GatewayReadiness:
    engine: AsyncEngine
    bridge: StreamBridge
    accepting: bool = False
    # Permanent for this process: only a restart takes the deployment lock again.
    deployment_gate_lost: bool = False

    async def check(self) -> bool:
        if not self.accepting:
            return False
        try:
            async with asyncio.timeout(READINESS_TIMEOUT_SECONDS):
                async with self.engine.connect() as connection:
                    # Startup owns schema compatibility; migrations are offline.
                    await connection.execute(text("SELECT 1"))
                await self.bridge.check_health()
        except Exception:
            # Driver exceptions may contain credentials or configuration parameters.
            return False
        return self.accepting
