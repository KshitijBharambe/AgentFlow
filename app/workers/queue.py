from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from app.config import Settings, get_settings
from app.observability.logging import get_logger
from app.redis_client import redis_client

log = get_logger(__name__)

_TASK_FIELD = "payload"


@dataclass(frozen=True)
class QueuedTask:
    message_id: str
    task_id: uuid.UUID
    user_id: str
    attempts: int
    payload: dict[str, Any]


class TaskQueue:
    """Thin wrapper around Redis Streams. Owns nothing else."""

    def __init__(self, settings: Settings | None = None, client: Redis | None = None) -> None:
        self.settings = settings or get_settings()
        self.client = client or redis_client()

    @property
    def stream(self) -> str:
        return self.settings.queue_stream

    @property
    def dlq_stream(self) -> str:
        return self.settings.queue_dlq_stream

    @property
    def group(self) -> str:
        return self.settings.queue_consumer_group

    async def ensure_group(self) -> None:
        try:
            await self.client.xgroup_create(self.stream, self.group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def enqueue(self, task_id: uuid.UUID, user_id: str, payload: dict[str, Any]) -> str:
        body = {
            "task_id": str(task_id),
            "user_id": user_id,
            "attempts": 0,
            "payload": payload,
        }
        return await self.client.xadd(self.stream, {_TASK_FIELD: json.dumps(body)})

    async def claim(self, consumer: str, count: int, block_ms: int) -> list[QueuedTask]:
        resp = await self.client.xreadgroup(
            self.group,
            consumer,
            {self.stream: ">"},
            count=count,
            block=block_ms,
        )
        return self._unpack(resp)

    async def replay_pending(self, consumer: str, count: int) -> list[QueuedTask]:
        resp = await self.client.xreadgroup(
            self.group,
            consumer,
            {self.stream: "0"},
            count=count,
        )
        return self._unpack(resp)

    async def ack(self, message_id: str) -> None:
        await self.client.xack(self.stream, self.group, message_id)
        await self.client.xdel(self.stream, message_id)

    async def park_dlq(self, task: QueuedTask, reason: str) -> None:
        body = {
            "task_id": str(task.task_id),
            "user_id": task.user_id,
            "attempts": task.attempts,
            "payload": task.payload,
            "reason": reason,
        }
        await self.client.xadd(self.dlq_stream, {_TASK_FIELD: json.dumps(body)})
        await self.ack(task.message_id)

    async def requeue(self, task: QueuedTask) -> None:
        body = {
            "task_id": str(task.task_id),
            "user_id": task.user_id,
            "attempts": task.attempts + 1,
            "payload": task.payload,
        }
        await self.client.xadd(self.stream, {_TASK_FIELD: json.dumps(body)})
        await self.ack(task.message_id)

    async def depth(self) -> int:
        return int(await self.client.xlen(self.stream))

    @staticmethod
    def _unpack(resp: Any) -> list[QueuedTask]:
        out: list[QueuedTask] = []
        if not resp:
            return out
        for _stream, messages in resp:
            for message_id, fields in messages:
                raw = fields.get(_TASK_FIELD)
                if raw is None:
                    log.warning("queue.skip_malformed", message_id=message_id)
                    continue
                body = json.loads(raw)
                out.append(
                    QueuedTask(
                        message_id=message_id,
                        task_id=uuid.UUID(body["task_id"]),
                        user_id=body["user_id"],
                        attempts=int(body.get("attempts", 0)),
                        payload=body.get("payload", {}),
                    )
                )
        return out
