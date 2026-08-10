from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator


class RunStatus(StrEnum):
    queued = "READY"
    running = "RUNNING"
    succeeded = "SUCCEEDED"
    failed = "FAILED"


class ApifyRun(BaseModel):
    id: str
    actId: str
    defaultDatasetId: str
    status: RunStatus = RunStatus.queued
    startedAt: datetime
    finishedAt: datetime | None = None
    poll_count: int = Field(default=0, exclude=True)


class FaultEffect(BaseModel):
    type: Literal["normal", "http_error", "latency", "malformed_body"]
    status: int | None = None
    delay_ms: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_effect(self) -> FaultEffect:
        if self.type == "http_error" and self.status is None:
            raise ValueError("http_error requires status")
        if self.type == "latency" and self.delay_ms is None:
            raise ValueError("latency requires delay_ms")
        return self


class FaultRuleCreate(BaseModel):
    provider: str
    operation: str
    times: int | None = Field(default=None, ge=1)
    effect: FaultEffect
    then: FaultEffect | None = None
    priority: int = 0


class FaultRule(FaultRuleCreate):
    id: str = Field(default_factory=lambda: str(uuid4()))
    consumed: int = 0


class TrafficEntry(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    duration_ms: float
    provider: str
    operation: str
    method: str
    url: str
    query: dict[str, str] = Field(default_factory=dict)
    request_headers: dict[str, str] = Field(default_factory=dict)
    request_body: Any = None
    response_status: int
    response_headers: dict[str, str] = Field(default_factory=dict)
    response_body: Any = None
    matched_fault_rule: str | None = None
    attempt_number: int = 1
    callback_ids: list[str] = Field(default_factory=list)


class ClockUpdate(BaseModel):
    now: datetime


class ClockView(BaseModel):
    now: datetime
    seed: int


class CallbackRecord(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    provider: str
    target_url: str
    status: Literal["pending", "delivered", "failed"] = "pending"
    payload: Any
    attempts: int = 0
