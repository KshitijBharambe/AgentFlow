"""End-to-end smoke: POST /tasks → row in Postgres → entry on stream → worker claims it.

Skipped automatically when Docker is unavailable."""
from __future__ import annotations

import asyncio
import importlib
import os
import socket
import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

testcontainers_pg = pytest.importorskip("testcontainers.postgres")
testcontainers_redis = pytest.importorskip("testcontainers.redis")


def _docker_running() -> bool:
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(0.5)
        path = os.environ.get("DOCKER_HOST", "").removeprefix("unix://")
        candidates = [path, os.path.expanduser("~/.docker/run/docker.sock"), "/var/run/docker.sock"]
        for p in candidates:
            if p and os.path.exists(p):
                s.connect(p)
                s.close()
                return True
    except OSError:
        return False
    return False


pytestmark = pytest.mark.skipif(not _docker_running(), reason="docker not running")


@pytest_asyncio.fixture()
async def stack() -> AsyncIterator[dict[str, str]]:
    pg = testcontainers_pg.PostgresContainer("pgvector/pgvector:pg16")
    redis_c = testcontainers_redis.RedisContainer("redis:7-alpine")
    pg.start()
    redis_c.start()
    try:
        sync_dsn = pg.get_connection_url().replace("postgresql+psycopg2", "postgresql")
        async_dsn = sync_dsn.replace("postgresql://", "postgresql+psycopg://")
        redis_url = f"redis://{redis_c.get_container_host_ip()}:{redis_c.get_exposed_port(6379)}/0"
        os.environ["DATABASE_URL"] = async_dsn
        os.environ["DATABASE_DSN_SYNC"] = sync_dsn
        os.environ["REDIS_URL"] = redis_url
        yield {"sync_dsn": sync_dsn, "async_dsn": async_dsn, "redis_url": redis_url}
    finally:
        redis_c.stop()
        pg.stop()


@pytest.mark.asyncio
async def test_post_task_then_worker_claims(stack: dict[str, str]) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", stack["sync_dsn"])
    command.upgrade(cfg, "head")

    # reset settings/engines so they pick up new env
    from app import config as cfg_mod
    from app import db as db_mod
    from app import redis_client as redis_mod

    cfg_mod.get_settings.cache_clear()
    db_mod.engine.cache_clear()
    db_mod.session_factory.cache_clear()
    redis_mod.redis_client.cache_clear()

    # seed key
    from app.cli import _seed_key

    key = await _seed_key("u-test", [])

    main_mod = importlib.import_module("app.main")
    httpx = pytest.importorskip("httpx")
    from httpx import ASGITransport, AsyncClient

    transport = ASGITransport(app=main_mod.create_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        s = await client.post(
            "/sessions",
            headers={"Authorization": f"Bearer {key}"},
            json={"metadata": {"src": "test"}},
        )
        assert s.status_code == 201, s.text
        sid = s.json()["id"]

        idem = str(uuid.uuid4())
        r1 = await client.post(
            "/tasks",
            headers={"Authorization": f"Bearer {key}", "Idempotency-Key": idem},
            json={"session_id": sid, "task_class": "single_tool", "input": {"q": "hi"}},
        )
        assert r1.status_code == 202, r1.text
        tid = r1.json()["id"]

        r2 = await client.post(
            "/tasks",
            headers={"Authorization": f"Bearer {key}", "Idempotency-Key": idem},
            json={"session_id": sid, "task_class": "single_tool", "input": {"q": "hi"}},
        )
        assert r2.status_code == 200
        assert r2.json()["id"] == tid

    from app.workers.queue import TaskQueue
    queue = TaskQueue()
    assert await queue.depth() == 1

    from app.workers.runner import WorkerRunner
    worker = WorkerRunner(consumer_name="test-worker")
    task = asyncio.create_task(worker.run())
    try:
        for _ in range(50):
            await asyncio.sleep(0.2)
            from sqlalchemy import select
            from app.db import session_factory
            from app.models.db import Task
            async with session_factory()() as s:
                row = await s.scalar(select(Task).where(Task.id == uuid.UUID(tid)))
                if row and row.status in ("completed", "failed", "cancelled"):
                    assert row.status == "completed"
                    return
        pytest.fail("task did not reach terminal status")
    finally:
        worker.request_stop()
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
