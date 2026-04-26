from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, db_session, require_api_key
from app.models.api import CreateSessionRequest, SessionOut
from app.models.db import Session

router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.post("", response_model=SessionOut, status_code=status.HTTP_201_CREATED)
async def create_session(
    body: CreateSessionRequest,
    auth: AuthContext = Depends(require_api_key),
    db: AsyncSession = Depends(db_session),
) -> SessionOut:
    row = Session(user_id=auth.user_id, metadata_json=body.metadata)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return SessionOut(
        id=row.id, user_id=row.user_id, metadata=row.metadata_json, created_at=row.created_at
    )
