from __future__ import annotations

import asyncio
import uuid

import pytest

from app.config import get_settings
from app.orchestrator.graph import build_graph, build_langgraph_graph, state_from_lg, state_to_lg
from app.orchestrator.state import TaskClass, TaskState


def _state(task_class: TaskClass, *, memory_disabled: bool = False) -> TaskState:
    return TaskState(
        task_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        user_id="u-1",
        task_class=task_class,
        input={"q": "hello"},
        memory_disabled=memory_disabled,
    )


@pytest.mark.parametrize("task_class", ["single_tool", "multi_step", "memory_dependent"])
def test_graph_completes_for_each_task_class(task_class: TaskClass) -> None:
    graph = build_graph()
    final = asyncio.run(graph.run(_state(task_class)))
    assert final.response is not None
    assert final.response["status"] == "ok"
    assert final.response["task_class"] == task_class
    assert final.validation is not None
    assert final.validation.passed is True
    assert final.step_count > 0


def test_graph_step_counter_aborts_runaway() -> None:
    # deep=True prevents mutating the shared cached GraphConfig via shallow copy
    settings = get_settings().model_copy(update={}, deep=True)
    settings.graph.max_steps = 2
    graph = build_graph(settings)
    final = asyncio.run(graph.run(_state("multi_step")))
    assert final.response is not None
    assert final.response["status"] == "error"
    assert final.error == "step_limit_exceeded"


def test_cancellation_short_circuits() -> None:
    graph = build_graph()
    state = _state("single_tool").model_copy(update={"cancelled": True})
    final = asyncio.run(graph.run(state))
    assert final.response == {"status": "cancelled"}


# ---------------------------------------------------------------------------
# LangGraph StateGraph (no checkpointer — in-memory run)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("task_class", ["single_tool", "multi_step", "memory_dependent"])
@pytest.mark.asyncio
async def test_langgraph_completes_for_each_task_class(task_class: TaskClass) -> None:
    lg = build_langgraph_graph()  # no checkpointer
    state = _state(task_class)
    result = await lg.ainvoke(state_to_lg(state))
    final = state_from_lg(result)
    assert final.response is not None
    assert final.response["status"] == "ok"
    assert final.response["task_class"] == task_class
    assert final.validation is not None
    assert final.validation.passed is True


@pytest.mark.asyncio
async def test_langgraph_state_round_trip() -> None:
    state = _state("single_tool")
    assert state_from_lg(state_to_lg(state)).task_id == state.task_id
