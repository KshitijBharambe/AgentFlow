from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db import get_db
from app.models.db import ApiKey
from app.observability.logging import set_request_id, set_user_id
from app.security.api_keys import hash_key

_BEARER_PREFIX = "Bearer "


@dataclass(frozen=True)
class AuthContext:
    user_id: str
    api_key_id: uuid.UUID
    scopes: list[str]


async def db_session() -> AsyncIterator[AsyncSession]:
    async for s in get_db():
        yield s


def settings_dep() -> Settings:
    return get_settings()


async def request_id_dep(request: Request) -> str:
    rid = request.headers.get("x-request-id") or str(uuid.uuid4())
    set_request_id(rid)
    return rid


async def require_api_key(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(db_session),
) -> AuthContext:
    if not authorization or not authorization.startswith(_BEARER_PREFIX):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    token = authorization[len(_BEARER_PREFIX) :].strip()
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "empty bearer token")

    digest = hash_key(token)
    row = await db.scalar(select(ApiKey).where(ApiKey.key_hash == digest))
    if row is None or row.revoked_at is not None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid api key")

    set_user_id(row.user_id)
    return AuthContext(user_id=row.user_id, api_key_id=row.id, scopes=list(row.scopes or []))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
