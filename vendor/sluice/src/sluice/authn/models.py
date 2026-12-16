from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ServicePrincipal:
    """Trusted identity produced by Gateway service authentication."""

    service_id: str
