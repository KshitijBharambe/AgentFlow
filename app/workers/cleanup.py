"""Daily cleanup job stub — purges expired semantic memories.

Phase 4: stub wires the SQL; scheduling (cron/celery/apscheduler) deferred.
Call ``run_cleanup()`` from a scheduled entrypoint or cron-triggered Lambda.
"""
from __future__ import annotations

from app.observability.logging import get_logger

log = get_logger(__name__)


async def run_cleanup() -> int:
    """Delete semantic_memories rows whose expires_at has passed.

    Returns number of rows deleted.
    """
    from sqlalchemy import text
    from app.db import session_factory

    async with session_factory()() as s, s.begin():
        result = await s.execute(
            text("DELETE FROM semantic_memories WHERE expires_at IS NOT NULL AND expires_at <= NOW()")
        )
        deleted = result.rowcount

    log.info("cleanup.expired_memories_deleted", count=deleted)
    return deleted
