from __future__ import annotations

from functools import lru_cache

from redis.asyncio import Redis

from app.config import get_settings


@lru_cache(maxsize=1)
def redis_client() -> Redis:
    return Redis.from_url(
        get_settings().redis_url, decode_responses=True, health_check_interval=30
    )


async def close_redis() -> None:
    client = redis_client()
    await client.aclose()
    redis_client.cache_clear()
