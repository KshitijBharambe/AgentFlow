"""Phase 2 checkpoint survival test.

Verifies that the LangGraph postgres checkpointer persists state after a
successful graph run so a worker restart can detect and skip already-completed
tasks (or resume in future phases).

Skipped automatically when Docker is unavailable.
"""
from __future__ import annotations

import os
import socket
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
def pg_dsn(tmp_path):  # type: ignore[no-untyped-def]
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

    from app import config as cfg_mod
    from app import db as db_mod

    cfg_mod.get_settings.cache_clear()
    db_mod.engine.cache_clear()
    db_mod.session_factory.cache_clear()

    yield sync_dsn

    pg.stop()


@pytest.mark.asyncio
async def test_checkpoint_persisted_after_run(pg_dsn: str) -> None:
    """After graph completes, a checkpoint row exists for the task thread_id."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from app.config import get_settings
    from app.orchestrator.graph import build_langgraph_graph, state_to_lg
    from app.orchestrator.state import TaskState

    task_id = uuid.uuid4()
    session_id = uuid.uuid4()
    state = TaskState(
        task_id=task_id,
        session_id=session_id,
        user_id="u-test",
        task_class="single_tool",
        input={"q": "checkpoint test"},
    )
    thread_cfg = {"configurable": {"thread_id": str(task_id)}}

    async with AsyncPostgresSaver.from_conn_string(pg_dsn) as saver:
        await saver.setup()
        lg = build_langgraph_graph(get_settings(), checkpointer=saver)
        final = await lg.ainvoke(state_to_lg(state), config=thread_cfg)
        assert final["response"] is not None
        assert final["response"]["status"] == "ok"

        # Checkpoint must exist for this thread
        cp = await saver.aget(thread_cfg)
        assert cp is not None, "No checkpoint found after graph run"
        cp_state = cp.checkpoint["channel_values"]
        assert cp_state.get("task_id") == str(task_id)
        assert cp_state.get("response") is not None


@pytest.mark.asyncio
async def test_all_task_classes_checkpoint(pg_dsn: str) -> None:
    """All 3 task classes complete and produce checkpoints."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from app.config import get_settings
    from app.orchestrator.graph import build_langgraph_graph, state_to_lg
    from app.orchestrator.state import TaskState

    settings = get_settings()

    async with AsyncPostgresSaver.from_conn_string(pg_dsn) as saver:
        await saver.setup()
        for task_class in ("single_tool", "multi_step", "memory_dependent"):
            task_id = uuid.uuid4()
            state = TaskState(
                task_id=task_id,
                session_id=uuid.uuid4(),
                user_id="u-test",
                task_class=task_class,  # type: ignore[arg-type]
                input={"q": f"test {task_class}"},
            )
            thread_cfg = {"configurable": {"thread_id": str(task_id)}}
            lg = build_langgraph_graph(settings, checkpointer=saver)
            final = await lg.ainvoke(state_to_lg(state), config=thread_cfg)
            assert final["response"]["status"] == "ok", f"{task_class} failed: {final}"
            cp = await saver.aget(thread_cfg)
            assert cp is not None, f"No checkpoint for {task_class}"
