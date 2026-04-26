from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

EventName = Literal["task.status", "task.token", "task.tool", "task.done", "task.error"]


class StreamEvent(BaseModel):
    event: EventName
    data: dict[str, Any]
    ts: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


def event_channel(session_id: str) -> str:
    return f"stream:session:{session_id}"
