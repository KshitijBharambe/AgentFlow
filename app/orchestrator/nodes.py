from __future__ import annotations

import time
from typing import Any

from app.agents import memory_agent, supervisor, tool_worker, validator
from app.observability.logging import get_logger
from app.observability.metrics import graph_step_seconds
from app.orchestrator.routing import (
    GUARD_REASON_CANCELLED,
    GUARD_REASON_STEP_LIMIT,
    NODE_EXECUTE_WORKERS,
    NODE_INGEST,
    NODE_PERSIST_MEMORY,
    NODE_PLAN,
    NODE_RESPOND,
    NODE_RETRIEVE_MEMORY,
    NODE_ROUTE,
    NODE_VALIDATE,
    step_guard,
)
from app.orchestrator.state import TaskState

log = get_logger(__name__)


async def _timed(node: str, fn, state: TaskState) -> TaskState:  # type: ignore[no-untyped-def]
    from app.observability.tracing import get_tracer

    tracer = get_tracer("agentflow.graph")
    start = time.perf_counter()
    with tracer.start_as_current_span(f"graph.{node}") as span:
        span.set_attribute("task_id", str(state.task_id))
        span.set_attribute("task_class", state.task_class)
        span.set_attribute("step_count", state.step_count)
        try:
            out = await fn(state)
            return out
        except Exception as exc:
            span.record_exception(exc)
            raise
        finally:
            graph_step_seconds.labels(node=node).observe(time.perf_counter() - start)


def _bump(state: TaskState, **patch: Any) -> TaskState:
    data = state.model_dump()
    data.update(patch)
    data["step_count"] = state.step_count + 1
    return TaskState(**data)


async def ingest(state: TaskState) -> TaskState:
    return await _timed(NODE_INGEST, _ingest, state)


async def _ingest(state: TaskState) -> TaskState:
    log.info("graph.ingest", task_id=str(state.task_id), task_class=state.task_class)
    return _bump(state)


async def route(state: TaskState) -> TaskState:
    return await _timed(NODE_ROUTE, _route, state)


async def _route(state: TaskState) -> TaskState:
    return _bump(state)


async def retrieve_memory(state: TaskState) -> TaskState:
    return await _timed(NODE_RETRIEVE_MEMORY, _retrieve_memory, state)


async def _retrieve_memory(state: TaskState) -> TaskState:
    hits = await memory_agent.retrieve(state)
    return _bump(state, memory_hits=[h.model_dump() for h in hits])


async def plan(state: TaskState) -> TaskState:
    return await _timed(NODE_PLAN, _plan, state)


async def _plan(state: TaskState) -> TaskState:
    plan = supervisor.plan_for(state)
    return _bump(state, plan=plan)


async def execute_workers(state: TaskState, max_steps: int) -> TaskState:
    return await _timed(NODE_EXECUTE_WORKERS, lambda s: _execute_workers(s, max_steps), state)


async def _execute_workers(state: TaskState, max_steps: int) -> TaskState:
    results = list(state.worker_results)
    next_state = state
    for step in state.plan:
        ok, reason = step_guard(next_state, max_steps)
        if not ok:
            if reason == GUARD_REASON_CANCELLED:
                return _bump(next_state, cancelled=True)
            return _bump(next_state, error=reason)
        result = await tool_worker.execute_step(next_state, step)
        results.append(result.model_dump())
        next_state = _bump(next_state, worker_results=results)
        if result.error:
            return _bump(next_state, error=result.error)
    return next_state


async def validate_node(state: TaskState) -> TaskState:
    return await _timed(NODE_VALIDATE, _validate, state)


_MAX_VALIDATION_RETRIES = 1  # allow one replan; 2 total attempts

async def _validate(state: TaskState) -> TaskState:
    res = await validator.validate(state)
    attempts = state.validation_attempts + 1
    if not res.passed and attempts > _MAX_VALIDATION_RETRIES:
        return _bump(state, validation=res.model_dump(), validation_attempts=attempts, error="validation_failed")
    return _bump(state, validation=res.model_dump(), validation_attempts=attempts)


async def persist_memory(state: TaskState) -> TaskState:
    return await _timed(NODE_PERSIST_MEMORY, _persist_memory, state)


async def _persist_memory(state: TaskState) -> TaskState:
    if await memory_agent.should_persist(state):
        await memory_agent.persist(state)
    return _bump(state)


async def respond(state: TaskState) -> TaskState:
    return await _timed(NODE_RESPOND, _respond, state)


async def _respond(state: TaskState) -> TaskState:
    if state.error:
        response = {"status": "error", "reason": state.error}
    elif state.cancelled:
        response = {"status": "cancelled"}
    else:
        last = state.worker_results[-1] if state.worker_results else None
        response = {
            "status": "ok",
            "task_class": state.task_class,
            "result": last.output if last else None,
            "validation": state.validation.model_dump() if state.validation else None,
        }
    return _bump(state, response=response)
