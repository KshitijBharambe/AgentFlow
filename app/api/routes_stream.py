from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app.api.deps import AuthContext, db_session, require_api_key, settings_dep
from app.api.events import StreamEvent, event_channel
from app.config import Settings
from app.models.db import Session as SessionRow
from app.redis_client import redis_client

router = APIRouter(prefix="/stream", tags=["stream"])


async def _iter_events(
    session_id: uuid.UUID, request: Request, settings: Settings
) -> AsyncIterator[dict[str, str]]:
    pubsub = redis_client().pubsub()
    await pubsub.subscribe(event_channel(str(session_id)))
    keepalive = settings.stream.keepalive_seconds
    try:
        while not await request.is_disconnected():
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=keepalive)
            if message is None:
                yield {"event": "keepalive", "data": ""}
                continue
            payload = message.get("data", "")
            if isinstance(payload, bytes):
                payload = payload.decode("utf-8")
            yield {"event": "message", "data": payload}
            await asyncio.sleep(0)
    finally:
        await pubsub.unsubscribe(event_channel(str(session_id)))
        await pubsub.aclose()


@router.get("/{session_id}")
async def stream(
    session_id: uuid.UUID,
    request: Request,
    auth: AuthContext = Depends(require_api_key),
    db: AsyncSession = Depends(db_session),
    settings: Settings = Depends(settings_dep),
) -> EventSourceResponse:
    sess = await db.scalar(
        select(SessionRow).where(SessionRow.id == session_id, SessionRow.user_id == auth.user_id)
    )
    if sess is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "session not found")
    return EventSourceResponse(_iter_events(session_id, request, settings))


__all__ = ["router", "StreamEvent"]
