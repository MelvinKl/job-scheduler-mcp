"""Job Definition data model (spec: PLAN.md §2)."""

class PayloadValidationError(Exception):
    """Raised for invalid job definitions (bad names, SSRF, limits, ...)."""


"""Payload/trigger/options pydantic models (the contract of create_job)."""
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class ApiStep(BaseModel):
    type: Literal["api"] = "api"
    name: str | None = Field(None, max_length=64)
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    url: str
    headers: dict[str, str] = {}
    query: dict[str, str] = {}
    body: Any | None = None
    timeout_seconds: float | None = None
    fail_on_status: int = Field(400, ge=100, le=599)


class McpStep(BaseModel):
    type: Literal["mcp"] = "mcp"
    name: str | None = Field(None, max_length=64)
    url: str
    tool: str = Field(..., min_length=1, max_length=128)
    arguments: dict[str, Any] = {}
    headers: dict[str, str] = {}
    timeout_seconds: float | None = None


class JobPayload(BaseModel):
    steps: list[ApiStep | McpStep]
    fail_fast: bool = True


class JobTrigger(BaseModel):
    type: Literal["at", "now", "cron"]
    at: datetime | None = None
    cron: str | None = None
    timezone: str | None = None


class JobOptions(BaseModel):
    ttl_seconds: int | None = Field(None, ge=0)
    active_deadline_seconds: int | None = Field(None, ge=60)
    backoff_limit: int | None = Field(None, ge=0, le=16)
    backoff_limit_seconds: int | None = Field(None, ge=1)
    suspend: bool | None = None  # cron: start paused


class JobDefinition(BaseModel):
    name: str
    description: str | None = None
    trigger: JobTrigger
    payload: JobPayload
    options: JobOptions | None = None


class ValidatedDefinition(BaseModel):
    """A validated JobDefinition + derived values."""
    name: str
    description: str | None
    trigger: JobTrigger
    payload: JobPayload
    options: JobOptions | None
    at: datetime | None = None      # UTC, normalized
    cron_schedule: str | None = None  # converted expression
    timezone: str
    kind: Literal["one_shot", "cron"]
