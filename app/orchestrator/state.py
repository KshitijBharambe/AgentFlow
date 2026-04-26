from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TaskClass = Literal["single_tool", "multi_step", "memory_dependent"]


class MemoryHit(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: uuid.UUID
    content: str
    score: float
    source: Literal["structured", "semantic", "hot"]
    metadata: dict[str, Any] = Field(default_factory=dict)


class WorkerResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    worker: str
    output: dict[str, Any]
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None


class ValidationResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    passed: bool
    reasons: list[str] = Field(default_factory=list)
    score: float | None = None


class TaskState(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    task_id: uuid.UUID
    session_id: uuid.UUID
    user_id: str
    task_class: TaskClass
    input: dict[str, Any]
    memory_disabled: bool = False

    plan: list[dict[str, Any]] = Field(default_factory=list)
    memory_hits: list[MemoryHit] = Field(default_factory=list)
    worker_results: list[WorkerResult] = Field(default_factory=list)
    validation: ValidationResult | None = None
    response: dict[str, Any] | None = None

    step_count: int = 0
    validation_attempts: int = 0
    cancelled: bool = False
    error: str | None = None
    started_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class SessionState(BaseModel):
    """Aggregated context shared across tasks within a session.

    Persisted via langgraph checkpointer keyed on (session_id, task_id) thread.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: uuid.UUID
    user_id: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    last_task_id: uuid.UUID | None = None
    history_summary: str | None = None
