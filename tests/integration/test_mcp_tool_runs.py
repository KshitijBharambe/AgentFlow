"""Phase 3 integration tests — MCP tool execution + tool_runs persistence.

Tests cover:
  - Local stdio echo server called successfully; tool_run row written.
  - Unauthorized call blocked; tool_run row written with error.
  - Latency and retry_count visible in tool_runs.

Skipped automatically when Docker is unavailable.
"""
from __future__ import annotations

import os
import socket
import sys
import uuid

import pytest

testcontainers_pg = pytest.importorskip("testcontainers.postgres")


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


@pytest.fixture()
def pg_dsn():  # type: ignore[no-untyped-def]
    pg = testcontainers_pg.PostgresContainer("pgvector/pgvector:pg16")
    pg.start()
    sync_dsn = pg.get_connection_url().replace("postgresql+psycopg2", "postgresql")
    async_dsn = sync_dsn.replace("postgresql://", "postgresql+psycopg://")
    os.environ["DATABASE_URL"] = async_dsn
    os.environ["DATABASE_DSN_SYNC"] = sync_dsn

    from alembic import command
    from alembic.config import Config

    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", sync_dsn)
    command.upgrade(cfg, "head")

    from app import config as cfg_mod, db as db_mod
    cfg_mod.get_settings.cache_clear()
    db_mod.engine.cache_clear()
    db_mod.session_factory.cache_clear()

    # seed a session + task row so ToolRun FK is satisfied
    yield sync_dsn

    pg.stop()


async def _seed_task(session_id: uuid.UUID, task_id: uuid.UUID) -> None:
    from sqlalchemy import insert
    from app.db import session_factory
    from app.models.db import Session, Task

    async with session_factory()() as s, s.begin():
        s.add(Session(id=session_id, user_id="u-test"))
    async with session_factory()() as s, s.begin():
        s.add(
            Task(
                id=task_id,
                session_id=session_id,
                user_id="u-test",
                status="running",
                task_class="single_tool",
                input={"msg": "hello"},
            )
        )


@pytest.mark.asyncio
async def test_stdio_echo_tool_run_written(pg_dsn: str) -> None:
    """Call the echo_stdio server; verify tool_run row persisted."""
    from sqlalchemy import select
    from app.config import MCPServerConfig, RetryConfig, Settings
    from app.db import session_factory
    from app.mcp.client import MCPClient
    from app.mcp.registry import MCPRegistry
    from app.models.db import ToolRun

    session_id = uuid.uuid4()
    task_id = uuid.uuid4()
    await _seed_task(session_id, task_id)

    echo_stdio = os.path.abspath("mcp_servers/echo_stdio.py")
    settings = Settings.model_construct(
        mcp_servers=[
            MCPServerConfig(
                name="echo_stdio",
                transport="stdio",
                command=sys.executable,
                args=[echo_stdio],
            )
        ],
        mcp_allowlists={"tool_worker": ["echo"]},
        retry=RetryConfig(max_attempts=1),
    )
    registry = MCPRegistry(settings)
    client = MCPClient(registry)

    result = await client.execute_tool(
        server_name="echo_stdio",
        tool_name="echo",
        tool_input={"message": "hello"},
        agent_role="tool_worker",
        task_id=task_id,
    )
    assert "result" in result
    assert "stdio:hello" in str(result["result"])

    async with session_factory()() as s:
        rows = (await s.execute(select(ToolRun).where(ToolRun.task_id == task_id))).scalars().all()

    assert len(rows) == 1
    row = rows[0]
    assert row.tool == "echo"
    assert row.server == "echo_stdio"
    assert row.agent_role == "tool_worker"
    assert row.error is None
    assert row.latency_ms >= 0
    assert row.retry_count == 0
    assert row.input_hash is not None
    assert row.output_hash is not None


@pytest.mark.asyncio
async def test_unauthorized_tool_run_written_with_error(pg_dsn: str) -> None:
    """Unauthorized call is blocked and tool_run row records the error."""
    from sqlalchemy import select
    from app.config import MCPServerConfig, RetryConfig, Settings
    from app.db import session_factory
    from app.mcp.client import MCPClient, MCPUnauthorizedError
    from app.mcp.registry import MCPRegistry
    from app.models.db import ToolRun

    session_id = uuid.uuid4()
    task_id = uuid.uuid4()
    await _seed_task(session_id, task_id)

    settings = Settings.model_construct(
        mcp_servers=[
            MCPServerConfig(name="echo_stdio", transport="stdio", command=sys.executable, args=["x"])
        ],
        mcp_allowlists={"tool_worker": ["echo"]},
        retry=RetryConfig(max_attempts=1),
    )
    registry = MCPRegistry(settings)
    client = MCPClient(registry)

    with pytest.raises(MCPUnauthorizedError):
        await client.execute_tool(
            server_name="echo_stdio",
            tool_name="forbidden",
            tool_input={"message": "hi"},
            agent_role="tool_worker",
            task_id=task_id,
        )

    async with session_factory()() as s:
        rows = (await s.execute(select(ToolRun).where(ToolRun.task_id == task_id))).scalars().all()

    assert len(rows) == 1
    assert rows[0].error is not None
    assert "unauthorized" in rows[0].error
