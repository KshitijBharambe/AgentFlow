from __future__ import annotations

import json
from typing import Any

from app.observability.logging import get_logger
from app.orchestrator.state import MemoryHit, TaskState

log = get_logger(__name__)

_MEMORY_NAMESPACE = "task_facts"


async def retrieve(state: TaskState) -> list[MemoryHit]:
    """Retrieve relevant memories for the current task.

    Order: hot cache (Redis) → structured → semantic.
    Memory failures are non-fatal — returns [] rather than crashing the task.
    Returns [] when memory_disabled=True.
    """
    if state.memory_disabled:
        return []

    try:
        return await _retrieve_inner(state)
    except Exception:
        log.exception("memory.retrieve_failed", task_id=str(state.task_id))
        return []


async def _retrieve_inner(state: TaskState) -> list[MemoryHit]:
    from app.memory import redis_hot, semantic, structured

    # 1. Hot cache
    hits = await redis_hot.get_hits(state.user_id, state.session_id)
    if hits:
        return hits

    # 2. Structured: recent facts for this session
    facts = await structured.get_session_facts(state.user_id, state.session_id)
    hits = [
        MemoryHit(
            id=state.session_id,  # use session_id as proxy id for structured hits
            content=json.dumps(fact),
            score=1.0,
            source="structured",
            metadata=fact,
        )
        for fact in facts
    ]

    # 3. Semantic: vector similarity on task input
    query = json.dumps(state.input)
    semantic_hits = await semantic.search(
        user_id=state.user_id,
        query_text=query,
        k=5,
        session_id=state.session_id,
    )
    hits.extend(semantic_hits)

    # Populate hot cache with combined results
    for hit in hits:
        await redis_hot.put_hit(state.user_id, state.session_id, hit)

    return hits


async def should_persist(state: TaskState) -> bool:
    """Memory-worthy rubric: 5 yes/no checks.

    All must pass for a memory write to happen.
    """
    if state.memory_disabled or state.error:
        return False
    if state.validation is None or not state.validation.passed:
        return False

    # Rubric check 1: task produced at least one worker result
    if not state.worker_results:
        return False

    # Rubric check 2: final worker output is non-empty
    last = state.worker_results[-1]
    if not last.output:
        return False

    # Rubric check 3: no worker errors
    if any(r.error for r in state.worker_results):
        return False

    # Rubric check 4: task had meaningful input (not empty)
    if not state.input:
        return False

    # Rubric check 5: task class is memory-relevant
    # single_tool tasks with trivial echo output are not worth storing;
    # multi_step and memory_dependent tasks always are.
    if state.task_class == "single_tool":
        # Only store if output contains more than the echo of input
        output_str = json.dumps(last.output)
        input_str = json.dumps(state.input)
        if output_str == input_str:
            return False

    return True


async def persist(state: TaskState) -> None:
    """Write task facts to structured and semantic memory, then invalidate hot cache.

    Memory write failures are logged but do not propagate — memory is best-effort.
    """
    try:
        await _persist_inner(state)
    except Exception:
        log.exception("memory.persist_failed", task_id=str(state.task_id))


async def _persist_inner(state: TaskState) -> None:
    from app.memory import redis_hot, semantic, structured

    last = state.worker_results[-1] if state.worker_results else None
    if last is None:
        return

    # Structured: store task_class → last output keyed by task_id
    fact: dict[str, Any] = {
        "task_class": state.task_class,
        "input": state.input,
        "output": last.output,
    }
    await structured.upsert(
        user_id=state.user_id,
        namespace=_MEMORY_NAMESPACE,
        key=str(state.task_id),
        value=fact,
        session_id=state.session_id,
    )
    log.info("memory.persisted_structured", task_id=str(state.task_id))

    # Semantic: embed a summary of the task for future retrieval
    content = f"Task class: {state.task_class}. Input: {json.dumps(state.input)}. Output: {json.dumps(last.output)}"
    await semantic.insert(
        user_id=state.user_id,
        content=content,
        metadata={"task_id": str(state.task_id), "task_class": state.task_class},
        session_id=state.session_id,
    )
    log.info("memory.persisted_semantic", task_id=str(state.task_id))

    # Invalidate hot cache so next task gets fresh hits
    await redis_hot.invalidate(state.user_id, state.session_id)
