"""Structured memory CRUD (key-value facts per user/namespace/key)."""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db import session_factory
from app.models.db import StructuredMemory
from app.observability.logging import get_logger

log = get_logger(__name__)


async def get(user_id: str, namespace: str, key: str) -> dict[str, Any] | None:
    async with session_factory()() as s:
        row = await s.scalar(
            select(StructuredMemory).where(
                StructuredMemory.user_id == user_id,
                StructuredMemory.namespace == namespace,
                StructuredMemory.key == key,
            )
        )
    return row.value if row else None


async def upsert(
    user_id: str,
    namespace: str,
    key: str,
    value: dict[str, Any],
    session_id: uuid.UUID | None = None,
) -> None:
    stmt = (
        pg_insert(StructuredMemory)
        .values(
            user_id=user_id,
            namespace=namespace,
            key=key,
            value=value,
            session_id=session_id,
        )
        .on_conflict_do_update(
            index_elements=["user_id", "namespace", "key"],
            set_={"value": value, "session_id": session_id},
        )
    )
    async with session_factory()() as s, s.begin():
        await s.execute(stmt)


async def list_keys(user_id: str, namespace: str) -> list[str]:
    async with session_factory()() as s:
        rows = (
            await s.execute(
                select(StructuredMemory.key).where(
                    StructuredMemory.user_id == user_id,
                    StructuredMemory.namespace == namespace,
                )
            )
        ).scalars().all()
    return list(rows)


async def get_session_facts(
    user_id: str, session_id: uuid.UUID
) -> list[dict[str, Any]]:
    """Return all structured facts for a session."""
    async with session_factory()() as s:
        rows = (
            await s.execute(
                select(StructuredMemory).where(
                    StructuredMemory.user_id == user_id,
                    StructuredMemory.session_id == session_id,
                )
            )
        ).scalars().all()
    return [{"namespace": r.namespace, "key": r.key, "value": r.value} for r in rows]
