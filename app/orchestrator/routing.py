from __future__ import annotations

from typing import Final

from app.orchestrator.state import TaskState

NODE_INGEST: Final = "ingest"
NODE_ROUTE: Final = "route"
NODE_RETRIEVE_MEMORY: Final = "retrieve_memory"
NODE_PLAN: Final = "plan"
NODE_EXECUTE_WORKERS: Final = "execute_workers"
NODE_VALIDATE: Final = "validate"
NODE_PERSIST_MEMORY: Final = "persist_memory"
NODE_RESPOND: Final = "respond"

GUARD_REASON_STEP_LIMIT: Final = "step_limit_exceeded"
GUARD_REASON_CANCELLED: Final = "cancelled"


def after_validate(state: TaskState) -> str:
    """If validator failed, loop back to plan; otherwise persist memory."""
    if state.cancelled:
        return NODE_RESPOND
    if state.validation is not None and not state.validation.passed:
        return NODE_PLAN
    return NODE_PERSIST_MEMORY


def step_guard(state: TaskState, max_steps: int) -> tuple[bool, str | None]:
    if state.cancelled:
        return False, GUARD_REASON_CANCELLED
    if state.step_count >= max_steps:
        return False, GUARD_REASON_STEP_LIMIT
    return True, None
