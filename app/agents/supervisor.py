from __future__ import annotations

from app.orchestrator.state import TaskClass, TaskState

# Deterministic plan templates for the 3 MVP task classes. Each plan entry is
# a dict consumed by the worker layer; planners may augment fields, never the schema.
_TEMPLATES: dict[TaskClass, list[dict[str, str]]] = {
    "single_tool": [{"worker": "tool_worker", "step": "execute"}],
    "multi_step": [
        {"worker": "tool_worker", "step": "fetch"},
        {"worker": "tool_worker", "step": "transform"},
        {"worker": "tool_worker", "step": "summarise"},
    ],
    "memory_dependent": [
        {"worker": "memory_agent", "step": "retrieve"},
        {"worker": "tool_worker", "step": "execute"},
    ],
}


def plan_for(state: TaskState) -> list[dict[str, str]]:
    return [dict(entry) for entry in _TEMPLATES[state.task_class]]
