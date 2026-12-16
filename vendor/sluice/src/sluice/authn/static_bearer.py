import secrets
from dataclasses import dataclass, field

from fastapi import Request
from pydantic import SecretStr

from sluice.authn.models import ServicePrincipal

NEXUS_PLATFORM_SERVICE_ID = "nexus-platform"


@dataclass(frozen=True, slots=True)
class StaticBearerAuthenticator:
    """Authenticate the single trusted platform with rotating opaque tokens."""

    current_token: SecretStr = field(repr=False)
    previous_token: SecretStr | None = field(default=None, repr=False)

    async def authenticate(self, request: Request) -> ServicePrincipal | None:
        authorization_values = request.headers.getlist("authorization")
        if len(authorization_values) != 1:
            return None

        scheme, separator, presented_token = authorization_values[0].partition(" ")
        if (
            separator != " "
            or scheme.lower() != "bearer"
            or not presented_token
            or not presented_token.isascii()
            or any(character.isspace() for character in presented_token)
        ):
            return None

        matches_current = secrets.compare_digest(
            presented_token,
            self.current_token.get_secret_value(),
        )
        previous = self.previous_token
        matches_previous = previous is not None and secrets.compare_digest(
            presented_token,
            previous.get_secret_value(),
        )
        if not matches_current and not matches_previous:
            return None
        return ServicePrincipal(service_id=NEXUS_PLATFORM_SERVICE_ID)
