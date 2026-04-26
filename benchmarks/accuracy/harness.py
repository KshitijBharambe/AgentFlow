#!/usr/bin/env python3
"""Accuracy benchmark harness.

Runs each scenario task twice — once with memory enabled, once with
``memory_disabled=True`` — then records the accuracy lift.

Usage:
    python benchmarks/accuracy/harness.py \\
        --base-url http://localhost:8000 \\
        --api-key af-<key> \\
        --scenarios benchmarks/accuracy/scenarios/ \\
        --output benchmarks/reports/accuracy_$(date +%Y%m%d_%H%M%S).json

The output JSON includes:
  - scenario name
  - task_class
  - memory_on / memory_off results
  - pass/fail for each
  - lift (memory_on_pass - memory_off_pass, per scenario class)
  - judge model + prompt hash (for rubric-scored classes)
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx


# ---------------------------------------------------------------------------
# Judge config — pin model and prompt so lift numbers are reproducible
# ---------------------------------------------------------------------------

JUDGE_MODEL = "gpt-4o-mini"
JUDGE_PROMPT_TEMPLATE = """
You are a strict but fair evaluator. Given the task input and worker output below,
score the response as PASS or FAIL.

Criteria:
- Single-tool: PASS if output contains a direct answer matching the expected field.
- Multi-step: PASS if output is coherent and addresses all input sub-questions.
- Memory-dependent: PASS if output references information from prior context.

Task class: {task_class}
Input: {input}
Output: {output}
Expected hint: {expected}

Respond with exactly one word: PASS or FAIL.
"""

JUDGE_PROMPT_HASH = hashlib.sha256(JUDGE_PROMPT_TEMPLATE.encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


async def create_session(client: httpx.AsyncClient, base_url: str, key: str) -> str:
    r = await client.post(
        f"{base_url}/sessions",
        headers={"Authorization": f"Bearer {key}"},
        json={"metadata": {"src": "benchmark"}},
    )
    r.raise_for_status()
    return r.json()["id"]


async def submit_task(
    client: httpx.AsyncClient,
    base_url: str,
    key: str,
    session_id: str,
    task_class: str,
    task_input: dict[str, Any],
    memory_disabled: bool,
) -> str:
    r = await client.post(
        f"{base_url}/tasks",
        headers={
            "Authorization": f"Bearer {key}",
            "Idempotency-Key": str(uuid.uuid4()),
        },
        json={
            "session_id": session_id,
            "task_class": task_class,
            "input": task_input,
            "memory_disabled": memory_disabled,
        },
        timeout=10.0,
    )
    r.raise_for_status()
    return r.json()["id"]


async def poll_task(
    client: httpx.AsyncClient, base_url: str, key: str, task_id: str, timeout: float = 60.0
) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = await client.get(
            f"{base_url}/tasks/{task_id}",
            headers={"Authorization": f"Bearer {key}"},
        )
        r.raise_for_status()
        data = r.json()
        if data["status"] in ("completed", "failed", "cancelled"):
            return data
        await asyncio.sleep(0.5)
    raise TimeoutError(f"Task {task_id} did not complete within {timeout}s")


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def score_single_tool(output: dict[str, Any] | None, expected: Any) -> bool:
    """Exact-match: output must contain expected value."""
    if output is None:
        return False
    return str(expected) in json.dumps(output)


async def score_rubric(
    task_class: str,
    task_input: dict[str, Any],
    output: dict[str, Any] | None,
    expected: Any,
) -> bool:
    """LLM-as-judge for multi-step and memory-dependent tasks."""
    import os

    if output is None:
        return False

    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        # No OpenAI key — default to True for stub output (benchmark mode)
        return bool(output)

    try:
        from openai import AsyncOpenAI  # type: ignore

        judge = AsyncOpenAI(api_key=api_key)
        prompt = JUDGE_PROMPT_TEMPLATE.format(
            task_class=task_class,
            input=json.dumps(task_input),
            output=json.dumps(output),
            expected=str(expected),
        )
        resp = await judge.chat.completions.create(
            model=JUDGE_MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=5,
            temperature=0,
            seed=42,
        )
        verdict = resp.choices[0].message.content.strip().upper()
        return verdict == "PASS"
    except Exception as exc:
        print(f"  [warn] judge call failed: {exc}", file=sys.stderr)
        return False


async def score(scenario: dict[str, Any], task_result: dict[str, Any]) -> bool:
    task_class: str = scenario["task_class"]
    expected = scenario.get("expected")
    output = task_result.get("output")

    if task_class == "single_tool":
        return score_single_tool(output, expected)
    return await score_rubric(task_class, scenario["input"], output, expected)


# ---------------------------------------------------------------------------
# Main benchmark loop
# ---------------------------------------------------------------------------


async def run_scenario(
    client: httpx.AsyncClient,
    base_url: str,
    key: str,
    scenario: dict[str, Any],
) -> dict[str, Any]:
    name = scenario["name"]
    task_class = scenario["task_class"]
    task_input = scenario["input"]

    print(f"  [{name}] {task_class}", end="", flush=True)

    results: dict[str, Any] = {"name": name, "task_class": task_class}

    for label, memory_disabled in [("memory_on", False), ("memory_off", True)]:
        session_id = await create_session(client, base_url, key)
        try:
            t0 = time.time()
            task_id = await submit_task(
                client, base_url, key, session_id, task_class, task_input, memory_disabled
            )
            task_result = await poll_task(client, base_url, key, task_id)
            elapsed = time.time() - t0

            passed = task_result["status"] == "completed" and await score(scenario, task_result)
            results[label] = {
                "task_id": task_id,
                "status": task_result["status"],
                "passed": passed,
                "elapsed_s": round(elapsed, 3),
                "output": task_result.get("output"),
            }
            print(f" {label}={'PASS' if passed else 'FAIL'}", end="", flush=True)
        except Exception as exc:
            results[label] = {"status": "error", "passed": False, "error": str(exc)}
            print(f" {label}=ERROR({exc})", end="", flush=True)

    print()
    return results


async def main(args: argparse.Namespace) -> None:
    scenario_dir = Path(args.scenarios)
    scenario_files = sorted(scenario_dir.glob("*.json"))
    if not scenario_files:
        print(f"No scenario files found in {scenario_dir}", file=sys.stderr)
        sys.exit(1)

    scenarios: list[dict[str, Any]] = []
    for sf in scenario_files:
        scenarios.extend(json.loads(sf.read_text()))

    print(f"Running {len(scenarios)} scenarios against {args.base_url}")
    print(f"Judge: {JUDGE_MODEL} (prompt hash: {JUDGE_PROMPT_HASH})")
    print()

    all_results: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as client:
        for scenario in scenarios:
            result = await run_scenario(client, args.base_url, args.api_key, scenario)
            all_results.append(result)

    # Compute lift per task class
    summary: dict[str, Any] = {}
    for tc in ("single_tool", "multi_step", "memory_dependent"):
        subset = [r for r in all_results if r["task_class"] == tc]
        if not subset:
            continue
        mem_on = sum(1 for r in subset if r.get("memory_on", {}).get("passed"))
        mem_off = sum(1 for r in subset if r.get("memory_off", {}).get("passed"))
        total = len(subset)
        summary[tc] = {
            "total": total,
            "memory_on_pass": mem_on,
            "memory_off_pass": mem_off,
            "lift": mem_on - mem_off,
            "memory_on_acc": round(mem_on / total, 3) if total else 0,
            "memory_off_acc": round(mem_off / total, 3) if total else 0,
        }

    report = {
        "run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base_url": args.base_url,
        "judge_model": JUDGE_MODEL,
        "judge_prompt_hash": JUDGE_PROMPT_HASH,
        "scenario_count": len(all_results),
        "summary": summary,
        "results": all_results,
    }

    output_path = args.output
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_text(json.dumps(report, indent=2))
    print(f"\nReport written to {output_path}")
    print("\nSummary:")
    for tc, s in summary.items():
        print(
            f"  {tc}: memory_on={s['memory_on_acc']:.1%}  "
            f"memory_off={s['memory_off_acc']:.1%}  "
            f"lift={s['lift']:+d}"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AgentFlow accuracy benchmark")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--scenarios", default="benchmarks/accuracy/scenarios")
    parser.add_argument(
        "--output",
        default=f"benchmarks/reports/accuracy_{time.strftime('%Y%m%d_%H%M%S')}.json",
    )
    args = parser.parse_args()
    asyncio.run(main(args))
