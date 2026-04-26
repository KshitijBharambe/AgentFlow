from __future__ import annotations

from typing import Any

from app.config import get_settings
from app.orchestrator.state import TaskState, WorkerResult

STUB_TOOL_NAME = "stub.echo"


async def execute_step(state: TaskState, step: dict[str, str]) -> WorkerResult:
    """Execute one plan step.

    Phase 3: routes to MCPClient when the step specifies a real server+tool.
    Falls back to stub echo when no MCP servers are configured (unit tests, CI).
    """
    server = step.get("server")
    tool = step.get("tool")

    if server and tool and _mcp_available():
        return await _mcp_step(state, step, server, tool)
    return _stub_step(state, step)


def _mcp_available() -> bool:
    return bool(get_settings().mcp_servers)


async def _mcp_step(
    state: TaskState,
    step: dict[str, str],
    server_name: str,
    tool_name: str,
) -> WorkerResult:
    from app.mcp.client import MCPClient, MCPUnauthorizedError
    from app.mcp.registry import MCPRegistry

    registry = MCPRegistry()
    client = MCPClient(registry)
    agent_role = step.get("agent_role", "tool_worker")

    tool_input: dict[str, Any] = dict(state.input)

    try:
        output = await client.execute_tool(
            server_name=server_name,
            tool_name=tool_name,
            tool_input=tool_input,
            agent_role=agent_role,
            task_id=state.task_id,
        )
        tool_calls = [
            {
                "server": server_name,
                "tool": tool_name,
                "input": tool_input,
                "output": output,
            }
        ]
        return WorkerResult(
            worker=step.get("worker", "tool_worker"),
            output=output,
            tool_calls=tool_calls,
        )
    except MCPUnauthorizedError as exc:
        return WorkerResult(
            worker=step.get("worker", "tool_worker"),
            output={},
            error=str(exc),
        )
    except Exception as exc:
        return WorkerResult(
            worker=step.get("worker", "tool_worker"),
            output={},
            error=str(exc),
        )


def _stub_step(state: TaskState, step: dict[str, str]) -> WorkerResult:
    output: dict[str, Any] = {
        "step": step.get("step", "unknown"),
        "echo": state.input,
    }
    tool_calls = [{"server": "stub", "tool": STUB_TOOL_NAME, "input": state.input, "output": output}]
    return WorkerResult(worker=step.get("worker", "tool_worker"), output=output, tool_calls=tool_calls)
