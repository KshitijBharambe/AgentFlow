from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TaskStatus = Literal[
    "queued", "running", "waiting_retry", "completed", "failed", "cancelled"
]
TaskClass = Literal["single_tool", "multi_step", "memory_dependent"]


class CreateSessionRequest(BaseModel):
    metadata: dict[str, Any] = Field(default_factory=dict)


class SessionOut(BaseModel):
    id: uuid.UUID
    user_id: str
    metadata: dict[str, Any]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CreateTaskRequest(BaseModel):
    session_id: uuid.UUID
    task_class: TaskClass
    input: dict[str, Any]
    memory_disabled: bool = False


class TaskOut(BaseModel):
    id: uuid.UUID
    session_id: uuid.UUID
    user_id: str
    status: TaskStatus
    task_class: str
    input: dict[str, Any]
    output: dict[str, Any] | None
    error: str | None
    cancel_requested: bool
    memory_disabled: bool
    attempts: int
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class TaskListOut(BaseModel):
    items: list[TaskOut]
    next_cursor: str | None = None


class HealthOut(BaseModel):
    status: Literal["ok", "degraded", "down"]
    components: dict[str, str] = Field(default_factory=dict)


class ErrorOut(BaseModel):
    error: str
    detail: str | None = None
