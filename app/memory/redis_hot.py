"""Redis hot-cache layer for memory hits.

Stores recent MemoryHit objects as JSON in a Redis sorted set, scored by
insertion timestamp. TTL is set on the key so stale sessions self-clean.
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from app.config import get_settings
from app.memory.redis_keys import hot_memory_key
from app.observability.logging import get_logger
from app.orchestrator.state import MemoryHit

log = get_logger(__name__)

_MAX_HOT_ENTRIES = 50  # cap per session to bound memory


async def get_hits(user_id: str, session_id: uuid.UUID) -> list[MemoryHit]:
    """Return cached hits for the session, newest first."""
    from app.redis_client import redis_client

    key = hot_memory_key(user_id, str(session_id))
    try:
        raw_items = await redis_client().zrevrange(key, 0, _MAX_HOT_ENTRIES - 1)
        hits: list[MemoryHit] = []
        for raw in raw_items:
            try:
                hits.append(MemoryHit(**json.loads(raw)))
            except Exception:
                pass
        return hits
    except Exception:
        log.exception("hot_cache.get_failed", user_id=user_id)
        return []


async def put_hit(user_id: str, session_id: uuid.UUID, hit: MemoryHit) -> None:
    """Insert a hit into the hot cache, evicting oldest when at capacity."""
    from app.redis_client import redis_client

    key = hot_memory_key(user_id, str(session_id))
    ttl = get_settings().memory.hot_cache_ttl_seconds
    try:
        client = redis_client()
        score = time.time()
        await client.zadd(key, {json.dumps(hit.model_dump(mode="json")): score})
        await client.zremrangebyrank(key, 0, -(_MAX_HOT_ENTRIES + 1))
        await client.expire(key, ttl)
    except Exception:
        log.exception("hot_cache.put_failed", user_id=user_id)


async def invalidate(user_id: str, session_id: uuid.UUID) -> None:
    from app.redis_client import redis_client

    key = hot_memory_key(user_id, str(session_id))
    try:
        await redis_client().delete(key)
    except Exception:
        log.exception("hot_cache.invalidate_failed", user_id=user_id)
