from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text

from app.db import session_factory
from app.models.api import HealthOut
from app.redis_client import redis_client

router = APIRouter(tags=["health"])


@router.get("/health/live", response_model=HealthOut)
async def live() -> HealthOut:
    return HealthOut(status="ok", components={"process": "ok"})


@router.get("/health/ready", response_model=HealthOut)
async def ready() -> HealthOut:
    components: dict[str, str] = {}
    db_status = "ok"
    try:
        async with session_factory()() as s:
            await s.execute(text("SELECT 1"))
    except Exception as exc:
        db_status = f"down: {exc.__class__.__name__}"
    components["postgres"] = db_status

    redis_status = "ok"
    try:
        await redis_client().ping()
    except Exception as exc:
        redis_status = f"down: {exc.__class__.__name__}"
    components["redis"] = redis_status

    overall = "ok" if all(v == "ok" for v in components.values()) else "degraded"
    return HealthOut(status=overall, components=components)  # type: ignore[arg-type]
