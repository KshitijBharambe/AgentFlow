from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypedDict

from typing_extensions import Annotated

from app.config import Settings, get_settings
from app.orchestrator import nodes
from app.orchestrator.routing import (
    NODE_EXECUTE_WORKERS,
    NODE_INGEST,
    NODE_PERSIST_MEMORY,
    NODE_PLAN,
    NODE_RESPOND,
    NODE_RETRIEVE_MEMORY,
    NODE_ROUTE,
    NODE_VALIDATE,
    after_validate,
)
from app.orchestrator.state import TaskState

NodeFn = Callable[[TaskState], Awaitable[TaskState]]


# ---------------------------------------------------------------------------
# Pure-Python executor (used by unit tests — no Postgres required)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CompiledGraph:
    """Pure-Python graph executor.

    LangGraph's ``StateGraph`` is the production target; we keep a lightweight
    in-process executor with the same node/edge shape so unit tests don't need a
    Postgres checkpointer to verify routing. ``GraphRunner`` switches between
    LangGraph (when checkpoints are enabled) and this executor.
    """

    settings: Settings

    async def run(self, state: TaskState) -> TaskState:
        max_steps = self.settings.graph.max_steps
        node_order = [
            (NODE_INGEST, nodes.ingest),
            (NODE_ROUTE, nodes.route),
            (NODE_RETRIEVE_MEMORY, nodes.retrieve_memory),
        ]
        for _name, fn in node_order:
            state = await fn(state)
            if _short_circuit(state):
                return await nodes.respond(state)

        # Plan → execute → validate, with a single replan retry on validation failure.
        max_validation_loops = 2
        for _ in range(max_validation_loops):
            state = await nodes.plan(state)
            if _short_circuit(state):
                return await nodes.respond(state)
            state = await nodes.execute_workers(state, max_steps)
            if _short_circuit(state):
                return await nodes.respond(state)
            state = await nodes.validate_node(state)
            decision = after_validate(state)
            if decision == NODE_PERSIST_MEMORY:
                break
            if decision == NODE_RESPOND:
                return await nodes.respond(state)
            if state.step_count >= max_steps:
                return await nodes.respond(state.model_copy(update={"error": "step_limit_exceeded"}))
        else:
            # validation never passed within retry budget
            return await nodes.respond(state.model_copy(update={"error": "validation_failed"}))

        state = await nodes.persist_memory(state)
        return await nodes.respond(state)


def _short_circuit(state: TaskState) -> bool:
    return bool(state.cancelled or state.error)


def build_graph(settings: Settings | None = None) -> CompiledGraph:
    return CompiledGraph(settings=settings or get_settings())


# ---------------------------------------------------------------------------
# LangGraph StateGraph (production path — uses Postgres checkpointer)
# ---------------------------------------------------------------------------


def _replace(old: Any, new: Any) -> Any:  # noqa: ARG001
    return new


class LGState(TypedDict):
    """LangGraph-compatible state with replace-all reducers."""

    task_id: Annotated[str, _replace]
    session_id: Annotated[str, _replace]
    user_id: Annotated[str, _replace]
    task_class: Annotated[str, _replace]
    input: Annotated[dict[str, Any], _replace]
    memory_disabled: Annotated[bool, _replace]
    plan: Annotated[list[Any], _replace]
    memory_hits: Annotated[list[Any], _replace]
    worker_results: Annotated[list[Any], _replace]
    validation: Annotated[dict[str, Any] | None, _replace]
    response: Annotated[dict[str, Any] | None, _replace]
    step_count: Annotated[int, _replace]
    validation_attempts: Annotated[int, _replace]
    cancelled: Annotated[bool, _replace]
    error: Annotated[str | None, _replace]
    started_at: Annotated[str, _replace]


def state_to_lg(state: TaskState) -> LGState:
    d = state.model_dump(mode="json")
    return LGState(
        task_id=str(d["task_id"]),
        session_id=str(d["session_id"]),
        user_id=d["user_id"],
        task_class=d["task_class"],
        input=d["input"],
        memory_disabled=d["memory_disabled"],
        plan=d["plan"],
        memory_hits=d["memory_hits"],
        worker_results=d["worker_results"],
        validation=d["validation"],
        response=d["response"],
        step_count=d["step_count"],
        validation_attempts=d["validation_attempts"],
        cancelled=d["cancelled"],
        error=d["error"],
        started_at=d["started_at"],
    )


def state_from_lg(d: LGState) -> TaskState:
    return TaskState.model_validate(d)


def _wrap(fn: NodeFn) -> Callable[[LGState], Awaitable[LGState]]:
    async def wrapped(state: LGState) -> LGState:
        result = await fn(state_from_lg(state))
        return state_to_lg(result)

    return wrapped


def _wrap_ew(max_steps: int) -> Callable[[LGState], Awaitable[LGState]]:
    async def wrapped(state: LGState) -> LGState:
        result = await nodes.execute_workers(state_from_lg(state), max_steps)
        return state_to_lg(result)

    return wrapped


def _sc_router(next_node: str) -> Callable[[LGState], str]:
    def router(state: LGState) -> str:
        return NODE_RESPOND if (state.get("cancelled") or state.get("error")) else next_node

    return router


def _after_validate_lg(state: LGState) -> str:
    if state.get("cancelled") or state.get("error"):
        return NODE_RESPOND
    return after_validate(state_from_lg(state))


def build_langgraph_graph(settings: Settings | None = None, checkpointer: Any = None) -> Any:
    """Build a LangGraph StateGraph with optional Postgres checkpointer.

    When ``checkpointer`` is provided (production), state is persisted after
    every node so a worker crash is recoverable. Without a checkpointer the
    graph still runs correctly (used for local dev without Postgres).
    """
    from langgraph.graph import END, START, StateGraph  # local import — optional dep

    settings = settings or get_settings()
    max_steps = settings.graph.max_steps

    g: StateGraph = StateGraph(LGState)

    g.add_node(NODE_INGEST, _wrap(nodes.ingest))
    g.add_node(NODE_ROUTE, _wrap(nodes.route))
    g.add_node(NODE_RETRIEVE_MEMORY, _wrap(nodes.retrieve_memory))
    g.add_node(NODE_PLAN, _wrap(nodes.plan))
    g.add_node(NODE_EXECUTE_WORKERS, _wrap_ew(max_steps))
    g.add_node(NODE_VALIDATE, _wrap(nodes.validate_node))
    g.add_node(NODE_PERSIST_MEMORY, _wrap(nodes.persist_memory))
    g.add_node(NODE_RESPOND, _wrap(nodes.respond))

    g.add_edge(START, NODE_INGEST)

    for from_node, to_node in [
        (NODE_INGEST, NODE_ROUTE),
        (NODE_ROUTE, NODE_RETRIEVE_MEMORY),
        (NODE_RETRIEVE_MEMORY, NODE_PLAN),
        (NODE_PLAN, NODE_EXECUTE_WORKERS),
        (NODE_EXECUTE_WORKERS, NODE_VALIDATE),
        (NODE_PERSIST_MEMORY, NODE_RESPOND),
    ]:
        g.add_conditional_edges(from_node, _sc_router(to_node))

    g.add_conditional_edges(
        NODE_VALIDATE,
        _after_validate_lg,
        {NODE_PERSIST_MEMORY: NODE_PERSIST_MEMORY, NODE_PLAN: NODE_PLAN, NODE_RESPOND: NODE_RESPOND},
    )
    g.add_edge(NODE_RESPOND, END)

    return g.compile(checkpointer=checkpointer)
