import logging
from collections.abc import Awaitable, Callable

from fastapi import Request, Response, status
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from sluice.core.errors import GatewayError
from sluice.core.logging import format_exception_stack
from sluice.deps import get_service_authenticator, get_settings

logger = logging.getLogger(__name__)

_PUBLIC_HEALTH_METHODS = frozenset({"GET", "HEAD"})
_AUTHENTICATION_REQUIRED_DETAIL = {
    "code": "not_authenticated",
    "message": "Authentication required",
}


def _is_public_request(request: Request) -> bool:
    path = request.url.path.rstrip("/") or "/"
    return request.method.upper() in _PUBLIC_HEALTH_METHODS and path in {"/health", "/ready"}


class PlatformAuthenticationMiddleware(BaseHTTPMiddleware):
    """Authenticate the trusted platform before protected routes execute."""

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if _is_public_request(request):
            return await call_next(request)

        try:
            if get_settings(request).platform_auth_mode == "disabled":
                return await call_next(request)
            authenticator = get_service_authenticator(request)
        except GatewayError as exc:
            logger.error("Platform authenticator runtime dependency is unavailable")
            return exc.to_response()

        try:
            principal = await authenticator.authenticate(request)
        except Exception as exc:
            logger.error(
                "Platform authenticator failed unexpectedly (%s)\n%s",
                type(exc).__name__,
                format_exception_stack(exc),
            )
            return GatewayError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "GATEWAY_UNAVAILABLE",
                "Platform authentication is unavailable",
            ).to_response()

        if principal is None:
            return GatewayError(
                status.HTTP_401_UNAUTHORIZED,
                "NOT_AUTHENTICATED",
                "Authentication required",
                detail=_AUTHENTICATION_REQUIRED_DETAIL,
                headers={"WWW-Authenticate": 'Bearer realm="sluice"'},
            ).to_response()

        request.state.service_principal = principal
        return await call_next(request)
