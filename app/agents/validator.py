from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from pydantic import BaseModel, Field

from app.config import ValidatorMode, get_settings
from app.orchestrator.state import TaskState, ValidationResult, WorkerResult


class Rule(BaseModel):
    name: str
    check: Callable[[TaskState], bool] = Field(repr=False)
    reason: str

    model_config = {"arbitrary_types_allowed": True}


def _has_worker_results(state: TaskState) -> bool:
    return len(state.worker_results) > 0


def _no_worker_errors(state: TaskState) -> bool:
    return all(r.error is None for r in state.worker_results)


def _final_worker_has_output(state: TaskState) -> bool:
    if not state.worker_results:
        return False
    return bool(state.worker_results[-1].output)


DEFAULT_RULES: tuple[Rule, ...] = (
    Rule(name="has_worker_results", check=_has_worker_results, reason="no worker output produced"),
    Rule(name="no_worker_errors", check=_no_worker_errors, reason="worker reported error"),
    Rule(name="final_worker_has_output", check=_final_worker_has_output, reason="terminal worker produced empty output"),
)


def _output_against_schema(output: dict[str, Any], schema: dict[str, Any] | None) -> tuple[bool, list[str]]:
    if not schema:
        return True, []
    required = schema.get("required", [])
    missing = [k for k in required if k not in output]
    if missing:
        return False, [f"missing fields: {','.join(missing)}"]
    return True, []


def run_rules(state: TaskState, rules: Iterable[Rule] = DEFAULT_RULES) -> ValidationResult:
    failures: list[str] = []
    for rule in rules:
        if not rule.check(state):
            failures.append(rule.reason)
    schema = state.input.get("output_schema") if isinstance(state.input, dict) else None
    if state.worker_results:
        ok, schema_failures = _output_against_schema(state.worker_results[-1].output, schema)
        if not ok:
            failures.extend(schema_failures)
    if failures:
        return ValidationResult(passed=False, reasons=failures, score=0.0)
    return ValidationResult(passed=True, reasons=[], score=1.0)


async def validate(
    state: TaskState,
    *,
    mode: ValidatorMode | None = None,
) -> ValidationResult:
    chosen = mode or get_settings().validator_mode
    if chosen == "rules":
        return run_rules(state)
    rules_result = run_rules(state)
    if chosen == "hybrid" and rules_result.passed:
        return rules_result
    # `llm` and the failing-hybrid branch share an LLM-judge fallback that is wired
    # in Phase 4+. For MVP we return the rules outcome unchanged so behaviour is
    # deterministic.
    return rules_result


def last_worker(state: TaskState) -> WorkerResult | None:
    return state.worker_results[-1] if state.worker_results else None
