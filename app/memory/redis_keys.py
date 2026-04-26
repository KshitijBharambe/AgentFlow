"""Redis key namespace map for memory layer.

All memory-related Redis keys are defined here so renaming is a single-file change.
"""
from __future__ import annotations


def hot_memory_key(user_id: str, session_id: str) -> str:
    """Sorted-set key for hot-cache memory hits, scored by insertion time."""
    return f"memory:hot:{user_id}:{session_id}"


def session_memory_lock(session_id: str) -> str:
    """Advisory lock key for memory write serialization."""
    return f"memory:lock:{session_id}"
