from __future__ import annotations

import asyncio
import os
import signal
import socket
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone

from sqlalchemy import update

from app.api.events import StreamEvent, event_channel
from app.config import Settings, get_settings
from app.db import dispose_engine, session_factory
from app.models.db import Task, TaskEvent
from app.observability.logging import get_logger, set_request_id, set_task_id
from app.observability.metrics import (
    queue_depth,
    session_inflight,
    task_dispatch_latency_seconds,
    tasks_completed_total,
    worker_inflight,
)
from app.observability.setup import bootstrap_observability
from app.orchestrator.graph_runner import GraphRunner
from app.redis_client import close_redis, redis_client
from app.workers.queue import QueuedTask, TaskQueue

log = get_logger(__name__)


class WorkerRunner:
    def __init__(
        self,
        settings: Settings | None = None,
        consumer_name: str | None = None,
        runner: GraphRunner | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.queue = TaskQueue(self.settings)
        self.consumer = consumer_name or self._default_consumer_name()
        self.runner = runner or GraphRunner(self.settings)
        self._stop = asyncio.Event()
        # Per-session semaphores: limits concurrent tasks per session within this worker
        self._session_sems: dict[str, asyncio.Semaphore] = defaultdict(
            lambda: asyncio.Semaphore(self.settings.concurrency.per_session_max_inflight)
        )

    def _default_consumer_name(self) -> str:
        return f"{self.settings.queue_consumer_name_prefix}-{socket.gethostname()}-{os.getpid()}"

    def request_stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        await self.queue.ensure_group()
        log.info("worker.start", consumer=self.consumer, stream=self.queue.stream)

        replay = await self.queue.replay_pending(self.consumer, self.settings.concurrency.worker_batch_size)
        await asyncio.gather(*[self._process(t) for t in replay])

        while not self._stop.is_set():
            queue_depth.labels(stream=self.queue.stream).set(await self.queue.depth())
            batch = await self.queue.claim(
                self.consumer,
                count=self.settings.concurrency.worker_batch_size,
                block_ms=self.settings.concurrency.worker_consumer_block_ms,
            )
            if not batch:
                continue
            if self._stop.is_set():
                break
            # Process batch concurrently; semaphores gate per-session parallelism
            await asyncio.gather(*[self._process(t) for t in batch])

        log.info("worker.stop", consumer=self.consumer)

    async def _process(self, task: QueuedTask) -> None:
        session_id = task.payload.get("session_id", "unknown")
        sem = self._session_sems[session_id]

        set_request_id(str(uuid.uuid4()))
        set_task_id(str(task.task_id))

        async with sem:
            worker_inflight.inc()
            session_inflight.labels(session_id=session_id).inc()
            claim_time = time.time()
            try:
                task_dispatch_latency_seconds.observe(
                    claim_time - self._enqueue_time(task)
                )
            except Exception:
                pass

            try:
                await self._transition(task.task_id, "running", attempts_inc=1)
                await self._publish(session_id, "task.status", {"task_id": str(task.task_id), "status": "running"})

                result = await self.runner.run(task)

                if result.cancelled:
                    await self._terminal(task.task_id, "cancelled", error=None, output=None)
                    await self._publish(session_id, "task.status", {"task_id": str(task.task_id), "status": "cancelled"})
                elif result.error is not None:
                    if task.attempts + 1 >= self.settings.concurrency.dead_letter_after_attempts:
                        await self._terminal(task.task_id, "failed", error=result.error, output=None)
                        await self._publish(session_id, "task.error", {"task_id": str(task.task_id), "error": result.error})
                        await self.queue.park_dlq(task, reason=result.error)
                        return
                    await self._transition(task.task_id, "waiting_retry", error=result.error)
                    await self.queue.requeue(task)
                    return
                else:
                    await self._terminal(task.task_id, "completed", error=None, output=result.output)
                    await self._publish(session_id, "task.done", {"task_id": str(task.task_id), "output": result.output})
                await self.queue.ack(task.message_id)
            except Exception as exc:  # noqa: BLE001
                log.exception("worker.process_failed", task_id=str(task.task_id))
                await self._transition(task.task_id, "waiting_retry", error=str(exc))
                await self.queue.requeue(task)
            finally:
                worker_inflight.dec()
                session_inflight.labels(session_id=session_id).dec()
                set_task_id(None)

    @staticmethod
    def _enqueue_time(task: QueuedTask) -> float:
        # Redis stream message IDs are "<ms>-<seq>"; extract the ms part
        try:
            return int(task.message_id.split("-")[0]) / 1000.0
        except Exception:
            return time.time()

    async def _publish(self, session_id: str, event_name: str, data: dict) -> None:
        try:
            evt = StreamEvent(event=event_name, data=data)  # type: ignore[arg-type]
            await redis_client().publish(event_channel(session_id), evt.model_dump_json())
        except Exception:
            log.exception("worker.publish_failed", session_id=session_id)

    async def _transition(
        self, task_id: uuid.UUID, status: str, *, error: str | None = None, attempts_inc: int = 0
    ) -> None:
        async with session_factory()() as s, s.begin():
            values: dict[str, object] = {"status": status}
            if error is not None:
                values["error"] = error
            stmt = update(Task).where(Task.id == task_id).values(**values)
            if attempts_inc:
                stmt = update(Task).where(Task.id == task_id).values(
                    status=status,
                    error=values.get("error"),
                    attempts=Task.attempts + attempts_inc,
                )
            await s.execute(stmt)
            s.add(TaskEvent(task_id=task_id, event=f"task.{status}", data={}))

    async def _terminal(
        self,
        task_id: uuid.UUID,
        status: str,
        *,
        error: str | None,
        output: dict | None,
    ) -> None:
        async with session_factory()() as s, s.begin():
            await s.execute(
                update(Task)
                .where(Task.id == task_id)
                .values(
                    status=status,
                    error=error,
                    output=output,
                    completed_at=datetime.now(timezone.utc),
                )
            )
            s.add(TaskEvent(task_id=task_id, event=f"task.{status}", data={}))
        tasks_completed_total.labels(status=status).inc()


def _install_signal_handlers(worker: WorkerRunner, loop: asyncio.AbstractEventLoop) -> None:
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, worker.request_stop)


def main() -> None:
    bootstrap_observability()
    settings = get_settings()
    worker = WorkerRunner(settings)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    _install_signal_handlers(worker, loop)
    try:
        loop.run_until_complete(worker.run())
    finally:
        loop.run_until_complete(dispose_engine())
        loop.run_until_complete(close_redis())
        loop.close()


if __name__ == "__main__":
    main()
