"""平台类接口的出参模型（第 15.4 章：契约用 Pydantic，extra=forbid）。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class HealthChecks(BaseModel):
    model_config = ConfigDict(extra="forbid")

    database: Literal["ok", "down"]


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "degraded"]
    service: str
    version: str
    env: str
    checks: HealthChecks | None = None
    time: datetime


class VersionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api: str
    app_version: str
    schema_version: str | None = None
