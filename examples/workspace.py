"""Host-bound, loopback-only consumer-insights access for the examples."""

import httpx
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, SecretStr


class Workspace(BaseModel):
    """The local workspace and authorized project are chosen by the host."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)
    project_id: PositiveInt
    port: int = Field(default=8789, ge=1, le=65535)
    token: SecretStr = Field(min_length=1)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{self.port}",
            headers={"Authorization": f"Bearer {self.token.get_secret_value()}"},
            trust_env=False,
            timeout=15,
        )
