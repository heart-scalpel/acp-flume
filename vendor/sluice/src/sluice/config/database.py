from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy.engine import make_url

DatabaseBackend = Literal["postgres"]


class DatabaseConfig(BaseModel):
    """Trusted PostgreSQL database configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    backend: DatabaseBackend = "postgres"
    postgres_url: SecretStr | None = None
    echo_sql: bool = False
    pool_size: int = Field(default=5, ge=1)
    max_overflow: int = Field(default=5, ge=0)
    pool_timeout_seconds: float = Field(default=10, gt=0)
    connect_timeout_seconds: float = Field(default=10, gt=0)
    command_timeout_seconds: float = Field(default=30, gt=0)
    # PostgreSQL accepts positive millisecond durations up to INT_MAX.
    lock_timeout_seconds: float = Field(default=1, ge=0.001, le=2147483.647)
    statement_timeout_seconds: float = Field(default=3, ge=0.001, le=2147483.647)
    pool_recycle_seconds: int = Field(default=300, ge=1)

    @model_validator(mode="after")
    def validate_backend_settings(self) -> "DatabaseConfig":
        if self.postgres_url is None or not self.postgres_url.get_secret_value().strip():
            raise ValueError("database.postgres_url is required for the postgres backend")
        url = self.postgres_url.get_secret_value()
        if not url.startswith(("postgres://", "postgresql://", "postgresql+asyncpg://")):
            raise ValueError("database.postgres_url must be a PostgreSQL URL")
        try:
            parsed = make_url(url)
            if not parsed.host or not parsed.database or not parsed.database.strip():
                raise ValueError
            if parsed.port is not None and not 1 <= parsed.port <= 65535:
                raise ValueError
        except Exception:
            raise ValueError("database.postgres_url requires a valid host, port and database") from None
        return self

    @property
    def sqlalchemy_url(self) -> str:
        assert self.postgres_url is not None  # Validated above.
        url = self.postgres_url.get_secret_value()
        if url.startswith("postgresql+asyncpg://"):
            return url
        if url.startswith("postgresql://"):
            return url.replace("postgresql://", "postgresql+asyncpg://", 1)
        return url.replace("postgres://", "postgresql+asyncpg://", 1)
