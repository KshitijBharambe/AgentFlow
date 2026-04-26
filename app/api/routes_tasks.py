from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, db_session, require_api_key, settings_dep
from app.config import Settings
from app.models.api import CreateTaskRequest, TaskListOut, TaskOut
from app.models.db import Session as SessionRow
from app.models.db import Task
from sqlalchemy import func

from app.observability.logging import set_task_id
from app.observability.metrics import tasks_submitted_total
from app.workers.queue import TaskQueue

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.post(
    "",
    response_model=TaskOut,
    status_code=status.HTTP_202_ACCEPTED,
    responses={status.HTTP_200_OK: {"model": TaskOut, "description": "Idempotent replay"}},
)
async def create_task(
    body: CreateTaskRequest,
    response: Response,
    auth: AuthContext = Depends(require_api_key),
    db: AsyncSession = Depends(db_session),
    settings: Settings = Depends(settings_dep),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> TaskOut:
    sess = await db.scalar(
        select(SessionRow).where(SessionRow.id == body.session_id, SessionRow.user_id == auth.user_id)
    )
    if sess is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "session not found")

    # Backpressure: reject if session already has too many in-flight tasks
    in_flight = await db.scalar(
        select(func.count(Task.id)).where(
            Task.session_id == body.session_id,
            Task.status == "running",
        )
    ) or 0
    if in_flight >= settings.concurrency.per_session_max_inflight:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many in-flight tasks for this session",
            headers={"Retry-After": "5"},
        )

    if idempotency_key:
        existing = await db.scalar(
            select(Task).where(
                Task.user_id == auth.user_id, Task.idempotency_key == idempotency_key
            )
        )
        if existing is not None:
            response.status_code = status.HTTP_200_OK
            set_task_id(str(existing.id))
            return TaskOut.model_validate(existing)

    row = Task(
        session_id=body.session_id,
        user_id=auth.user_id,
        task_class=body.task_class,
        input=body.input,
        memory_disabled=body.memory_disabled,
        idempotency_key=idempotency_key,
        status="queued",
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await db.scalar(
            select(Task).where(
                Task.user_id == auth.user_id, Task.idempotency_key == idempotency_key
            )
        )
        if existing is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "idempotency conflict") from None
        response.status_code = status.HTTP_200_OK
        set_task_id(str(existing.id))
        return TaskOut.model_validate(existing)

    await db.refresh(row)
    set_task_id(str(row.id))

    queue = TaskQueue(settings)
    await queue.ensure_group()
    await queue.enqueue(
        row.id,
        auth.user_id,
        {"task_class": row.task_class, "session_id": str(row.session_id)},
    )
    tasks_submitted_total.labels(user_id=auth.user_id).inc()
    return TaskOut.model_validate(row)


@router.get("/{task_id}", response_model=TaskOut)
async def get_task(
    task_id: uuid.UUID,
    auth: AuthContext = Depends(require_api_key),
    db: AsyncSession = Depends(db_session),
) -> TaskOut:
    row = await db.scalar(
        select(Task).where(Task.id == task_id, Task.user_id == auth.user_id)
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "task not found")
    return TaskOut.model_validate(row)


@router.get("", response_model=TaskListOut)
async def list_tasks(
    auth: AuthContext = Depends(require_api_key),
    db: AsyncSession = Depends(db_session),
    session_id: uuid.UUID | None = Query(default=None),
    task_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
) -> TaskListOut:
    stmt = (
        select(Task)
        .where(Task.user_id == auth.user_id)
        .order_by(desc(Task.created_at))
        .limit(limit)
    )
    if session_id is not None:
        stmt = stmt.where(Task.session_id == session_id)
    if task_status is not None:
        stmt = stmt.where(Task.status == task_status)
    rows = (await db.scalars(stmt)).all()
    return TaskListOut(items=[TaskOut.model_validate(r) for r in rows])


@router.post("/{task_id}/cancel", response_model=TaskOut)
async def cancel_task(
    task_id: uuid.UUID,
    auth: AuthContext = Depends(require_api_key),
    db: AsyncSession = Depends(db_session),
    settings: Settings = Depends(settings_dep),
) -> TaskOut:
    row = await db.scalar(
        select(Task).where(Task.id == task_id, Task.user_id == auth.user_id)
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "task not found")
    if row.status in ("completed", "failed", "cancelled"):
        return TaskOut.model_validate(row)
    row.cancel_requested = True
    await db.commit()
    await db.refresh(row)

    from app.redis_client import redis_client  # lazy: avoid hot-path import cycles

    await redis_client().publish(f"task:{row.id}:cancel", "1")
    return TaskOut.model_validate(row)
