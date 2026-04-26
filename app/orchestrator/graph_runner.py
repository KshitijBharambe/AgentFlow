from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from app.config import Settings, get_settings
from app.db import session_factory
from app.models.db import Task
from app.observability.logging import get_logger
from app.orchestrator.checkpoints import checkpointer
from app.orchestrator.graph import build_graph, build_langgraph_graph, state_from_lg, state_to_lg
from app.orchestrator.state import TaskState
from app.redis_client import redis_client
from app.workers.queue import QueuedTask

log = get_logger(__name__)


@dataclass(frozen=True)
class GraphResult:
    output: dict[str, Any] | None
    error: str | None = None
    cancelled: bool = False


class GraphRunner:
    """Adapter between worker loop and the orchestrator graph.

    Uses the LangGraph StateGraph + Postgres checkpointer when available so
    that state is persisted after every node. Falls back to the pure-Python
    CompiledGraph for local dev / unit tests.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        runner: Any = None,
    ) -> None:
        self.settings = settings or get_settings()
        # Pure-Python fallback — always available
        self._fallback = runner or build_graph(self.settings)

    async def run(self, task: QueuedTask) -> GraphResult:
        state = await self._load_state(task)
        if state is None:
            return GraphResult(output=None, error="task missing")

        if await self._cancel_requested(task.task_id):
            state = state.model_copy(update={"cancelled": True})

        log.info("graph.run", task_id=str(task.task_id), task_class=state.task_class)

        from app.observability.tracing import get_tracer

        tracer = get_tracer("agentflow.runner")
        with tracer.start_as_current_span("task.execute") as span:
            span.set_attribute("task_id", str(task.task_id))
            span.set_attribute("task_class", state.task_class)
            return await self._run_graph(state)

    async def _run_graph(self, state: TaskState) -> GraphResult:
        async with checkpointer() as saver:
            if saver is not None:
                final = await self._run_langgraph(state, saver)
            else:
                final = await self._fallback.run(state)

        if final.cancelled:
            return GraphResult(output=final.response, cancelled=True)
        if final.error is not None:
            return GraphResult(output=final.response, error=final.error)
        return GraphResult(output=final.response)

    async def _run_langgraph(self, state: TaskState, saver: Any) -> TaskState:
        lg_graph = build_langgraph_graph(self.settings, checkpointer=saver)
        thread_cfg = {"configurable": {"thread_id": str(state.task_id)}}
        result = await lg_graph.ainvoke(state_to_lg(state), config=thread_cfg)
        return state_from_lg(result)

    async def _load_state(self, task: QueuedTask) -> TaskState | None:
        async with session_factory()() as s:
            row = await s.scalar(select(Task).where(Task.id == task.task_id))
        if row is None:
            return None
        return TaskState(
            task_id=row.id,
            session_id=row.session_id,
            user_id=row.user_id,
            task_class=row.task_class,  # type: ignore[arg-type]
            input=row.input,
            memory_disabled=row.memory_disabled,
        )

    async def _cancel_requested(self, task_id: uuid.UUID) -> bool:
        flag = await redis_client().get(f"task:{task_id}:cancel")
        if flag:
            return True
        async with session_factory()() as s:
            row = await s.scalar(select(Task.cancel_requested).where(Task.id == task_id))
        return bool(row)
