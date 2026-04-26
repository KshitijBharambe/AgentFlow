from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from app.config import get_settings
from app.mcp.policies import mcp_retry
from app.mcp.registry import MCPRegistry
from app.observability.logging import get_logger

if TYPE_CHECKING:
    from app.orchestrator.state import TaskState

log = get_logger(__name__)

# Module-level per-tool semaphores (shared within a process)
_tool_sems: dict[str, asyncio.Semaphore] = defaultdict(
    lambda: asyncio.Semaphore(get_settings().concurrency.per_tool_max_inflight)
)


class MCPUnauthorizedError(PermissionError):
    """Raised when the agent role is not allowed to call a tool."""


def build_tool_context(state: TaskState, agent_role: str) -> dict[str, Any]:
    return {
        "task_id": str(state.task_id),
        "session_id": str(state.session_id),
        "user_id": state.user_id,
        "agent_role": agent_role,
    }


def _sha256(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


class MCPClient:
    """Wraps MultiServerMCPClient, enforces allowlists, writes tool_runs, and gates per-tool concurrency."""

    def __init__(self, registry: MCPRegistry) -> None:
        self._registry = registry

    async def execute_tool(
        self,
        *,
        server_name: str,
        tool_name: str,
        tool_input: dict[str, Any],
        agent_role: str,
        task_id: uuid.UUID,
    ) -> dict[str, Any]:
        if not self._registry.is_allowed(agent_role, tool_name):
            await self._write_tool_run(
                task_id=task_id,
                server=server_name,
                tool=tool_name,
                agent_role=agent_role,
                tool_input=tool_input,
                output=None,
                latency_ms=0,
                retry_count=0,
                error=f"unauthorized: role '{agent_role}' cannot call '{tool_name}'",
            )
            raise MCPUnauthorizedError(
                f"Agent role '{agent_role}' is not authorized to call tool '{tool_name}'"
            )

        retry_cfg = self._registry.retry_config(server_name)
        attempts = [0]
        output: dict[str, Any] | None = None
        error: str | None = None
        start = time.perf_counter()

        from app.observability.tracing import get_tracer

        tracer = get_tracer("agentflow.mcp")
        sem = _tool_sems[tool_name]

        try:
            async with sem:
                with tracer.start_as_current_span("mcp.tool_call") as span:
                    span.set_attribute("mcp.server", server_name)
                    span.set_attribute("mcp.tool", tool_name)
                    span.set_attribute("agent_role", agent_role)

                    @mcp_retry(retry_cfg)
                    async def _call() -> dict[str, Any]:
                        attempts[0] += 1
                        return await self._raw_call(server_name, tool_name, tool_input)

                    output = await _call()
            return output
        except Exception as exc:
            error = str(exc)
            raise
        finally:
            latency_ms = int((time.perf_counter() - start) * 1000)
            retry_count = max(0, attempts[0] - 1)
            await self._write_tool_run(
                task_id=task_id,
                server=server_name,
                tool=tool_name,
                agent_role=agent_role,
                tool_input=tool_input,
                output=output,
                latency_ms=latency_ms,
                retry_count=retry_count,
                error=error,
            )

    async def _raw_call(
        self, server_name: str, tool_name: str, tool_input: dict[str, Any]
    ) -> dict[str, Any]:
        from langchain_mcp_adapters.client import MultiServerMCPClient

        conn = self._registry.connection_config([server_name])
        async with MultiServerMCPClient(conn) as client:
            tools = {t.name: t for t in await client.get_tools()}
            if tool_name not in tools:
                raise ValueError(f"Tool '{tool_name}' not found on server '{server_name}'")
            result = await tools[tool_name].ainvoke(tool_input)
            return {"result": result}

    async def _write_tool_run(
        self,
        *,
        task_id: uuid.UUID,
        server: str,
        tool: str,
        agent_role: str,
        tool_input: dict[str, Any],
        output: dict[str, Any] | None,
        latency_ms: int,
        retry_count: int,
        error: str | None,
    ) -> None:
        try:
            from app.db import session_factory
            from app.models.db import ToolRun

            async with session_factory()() as s, s.begin():
                s.add(
                    ToolRun(
                        task_id=task_id,
                        server=server,
                        tool=tool,
                        agent_role=agent_role,
                        input_hash=_sha256(tool_input),
                        output_hash=_sha256(output) if output is not None else None,
                        latency_ms=latency_ms,
                        retry_count=retry_count,
                        error=error,
                    )
                )
            log.info(
                "tool_run.written",
                server=server,
                tool=tool,
                latency_ms=latency_ms,
                retry_count=retry_count,
                ok=error is None,
            )
        except Exception:
            log.exception("tool_run.write_failed", server=server, tool=tool)
