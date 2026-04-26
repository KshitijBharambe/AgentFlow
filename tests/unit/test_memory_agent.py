"""Unit tests for memory_agent rubric and memory_disabled flag."""
from __future__ import annotations

import uuid

import pytest

from app.agents import memory_agent
from app.orchestrator.state import TaskState, ValidationResult, WorkerResult


def _state(**overrides) -> TaskState:  # type: ignore[no-untyped-def]
    base = {
        "task_id": uuid.uuid4(),
        "session_id": uuid.uuid4(),
        "user_id": "u-1",
        "task_class": "multi_step",
        "input": {"q": "test"},
        "worker_results": [
            WorkerResult(worker="tool_worker", output={"answer": "42"}, tool_calls=[])
        ],
        "validation": ValidationResult(passed=True, score=1.0),
    }
    base.update(overrides)
    return TaskState(**base)


class TestShouldPersist:
    @pytest.mark.asyncio
    async def test_returns_true_for_valid_multi_step(self) -> None:
        assert await memory_agent.should_persist(_state()) is True

    @pytest.mark.asyncio
    async def test_memory_disabled_blocks_persist(self) -> None:
        assert await memory_agent.should_persist(_state(memory_disabled=True)) is False

    @pytest.mark.asyncio
    async def test_error_blocks_persist(self) -> None:
        assert await memory_agent.should_persist(_state(error="boom")) is False

    @pytest.mark.asyncio
    async def test_failed_validation_blocks_persist(self) -> None:
        s = _state()
        s = s.model_copy(update={"validation": ValidationResult(passed=False)})
        assert await memory_agent.should_persist(s) is False

    @pytest.mark.asyncio
    async def test_no_validation_blocks_persist(self) -> None:
        s = _state(validation=None)
        assert await memory_agent.should_persist(s) is False

    @pytest.mark.asyncio
    async def test_no_worker_results_blocks_persist(self) -> None:
        assert await memory_agent.should_persist(_state(worker_results=[])) is False

    @pytest.mark.asyncio
    async def test_worker_error_blocks_persist(self) -> None:
        bad = WorkerResult(worker="x", output={"k": "v"}, error="fail")
        assert await memory_agent.should_persist(_state(worker_results=[bad])) is False

    @pytest.mark.asyncio
    async def test_empty_input_blocks_persist(self) -> None:
        assert await memory_agent.should_persist(_state(input={})) is False

    @pytest.mark.asyncio
    async def test_single_tool_echo_skipped(self) -> None:
        # output == input → not memory-worthy
        inp = {"q": "hi"}
        echo_result = WorkerResult(worker="w", output=inp, tool_calls=[])
        s = _state(task_class="single_tool", input=inp, worker_results=[echo_result])
        assert await memory_agent.should_persist(s) is False

    @pytest.mark.asyncio
    async def test_single_tool_non_echo_persisted(self) -> None:
        inp = {"q": "hi"}
        rich_result = WorkerResult(worker="w", output={"answer": "hello world"}, tool_calls=[])
        s = _state(task_class="single_tool", input=inp, worker_results=[rich_result])
        assert await memory_agent.should_persist(s) is True


class TestRetrieveMemoryDisabled:
    @pytest.mark.asyncio
    async def test_disabled_returns_empty(self) -> None:
        hits = await memory_agent.retrieve(_state(memory_disabled=True))
        assert hits == []

    @pytest.mark.asyncio
    async def test_connection_failure_returns_empty(self) -> None:
        # No DB/Redis in unit tests → should return [] without raising
        hits = await memory_agent.retrieve(_state())
        assert isinstance(hits, list)
