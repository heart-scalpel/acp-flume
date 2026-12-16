from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DeploymentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["single_instance", "multi_instance"] = "multi_instance"


class RunOwnershipConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    io_timeout_seconds: float = Field(default=3, gt=0, allow_inf_nan=False)
    lease_seconds: float = Field(default=30, ge=1)
    heartbeat_seconds: float = Field(default=10, gt=0)
    grace_seconds: float = Field(default=10, ge=0)
    reconcile_interval_seconds: float = Field(default=10, gt=0)

    @model_validator(mode="after")
    def validate_budgets(self):
        if self.heartbeat_seconds * 2 >= self.lease_seconds:
            raise ValueError("heartbeat_seconds must be less than half lease_seconds")
        return self
