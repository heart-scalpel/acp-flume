from typing import Annotated

from fastapi import APIRouter, Depends, Request, status

from sluice.core.errors import GatewayError
from sluice.deps import get_readiness
from sluice.readiness import GatewayReadiness
from sluice.schemas.errors import ERROR_RESPONSES
from sluice.schemas.health import HealthResponse

router = APIRouter(tags=["health"], responses=ERROR_RESPONSES)


@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    # Liveness stays independent of PostgreSQL and Redis, with one exception: a
    # process that lost its deployment gate never admits a Run again.
    readiness: GatewayReadiness | None = getattr(request.app.state, "readiness", None)
    if readiness is not None and readiness.deployment_gate_lost:
        raise GatewayError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "GATEWAY_UNAVAILABLE",
            "Deployment gate lost; restart the Gateway",
        )
    return HealthResponse()


@router.get("/ready")
async def ready(readiness: Annotated[GatewayReadiness, Depends(get_readiness)]) -> dict[str, str]:
    if not await readiness.check():
        raise GatewayError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "GATEWAY_UNAVAILABLE",
            "Gateway is not ready",
        )
    return {"status": "ready"}
