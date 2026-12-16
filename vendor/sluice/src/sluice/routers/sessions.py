from typing import Annotated

from fastapi import APIRouter, Path, Request, status

from sluice.core.errors import GatewayError
from sluice.core.ids import SESSION_ID_PATTERN
from sluice.deps import get_run_manager
from sluice.schemas.errors import ERROR_RESPONSES
from sluice.schemas.runs import RunResponse
from sluice.services import get_run_or_404

router = APIRouter(prefix="/api/sessions", tags=["sessions"], responses=ERROR_RESPONSES)


@router.get("/{session_id}/runs/{run_id}", response_model=RunResponse)
async def get_session_run(
    session_id: Annotated[str, Path(pattern=SESSION_ID_PATTERN)],
    run_id: str,
    request: Request,
) -> RunResponse:
    run = await get_run_or_404(request, run_id, session_id=session_id)
    return RunResponse.from_stored(run)


@router.get("/{session_id}/active-run", response_model=RunResponse)
async def get_active_session_run(
    session_id: Annotated[str, Path(pattern=SESSION_ID_PATTERN)],
    request: Request,
) -> RunResponse:
    run = await get_run_manager(request).get_active_by_session(session_id)
    if run is None or run.finalized_at is not None:
        raise GatewayError(status.HTTP_404_NOT_FOUND, "NO_ACTIVE_RUN", "Active Run not found")
    return RunResponse.from_stored(run)
