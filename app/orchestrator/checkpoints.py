from __future__ import annotations

from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
from typing import Any

from app.config import get_settings
from app.observability.logging import get_logger

log = get_logger(__name__)


@asynccontextmanager
async def checkpointer() -> AsyncIterator[Any]:
    """Yield a langgraph postgres checkpointer when available, else None.

    The graph layer runs without checkpoints during local unit tests; production
    paths require a real saver. We resolve at runtime so the import surface stays
    optional and CI can run without the optional native deps.
    """
    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver  # type: ignore
    except Exception as exc:  # noqa: BLE001
        log.warning("checkpoint.unavailable", reason=str(exc))
        yield None
        return

    dsn = get_settings().database_dsn_sync
    async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
        await saver.setup()
        yield saver
