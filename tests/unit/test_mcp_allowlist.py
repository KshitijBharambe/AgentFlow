"""Unit tests for MCPRegistry allowlist enforcement and MCPClient block path."""
from __future__ import annotations

import uuid

import pytest

from app.config import MCPServerConfig, RetryConfig, Settings
from app.mcp.registry import MCPRegistry


def _registry(allowlists: dict[str, list[str]], servers: list[MCPServerConfig] | None = None) -> MCPRegistry:
    settings = Settings.model_construct(
        mcp_servers=servers or [],
        mcp_allowlists=allowlists,
        retry=RetryConfig(),
    )
    return MCPRegistry(settings)


class TestAllowlist:
    def test_no_allowlist_entry_allows_any_tool(self) -> None:
        r = _registry({})
        assert r.is_allowed("tool_worker", "any.tool") is True

    def test_empty_allowlist_blocks_all(self) -> None:
        r = _registry({"tool_worker": []})
        assert r.is_allowed("tool_worker", "echo") is False

    def test_listed_tool_is_allowed(self) -> None:
        r = _registry({"tool_worker": ["echo", "search"]})
        assert r.is_allowed("tool_worker", "echo") is True

    def test_unlisted_tool_is_blocked(self) -> None:
        r = _registry({"tool_worker": ["echo"]})
        assert r.is_allowed("tool_worker", "search") is False

    def test_different_roles_have_independent_allowlists(self) -> None:
        r = _registry({
            "tool_worker": ["echo"],
            "supervisor": ["plan"],
        })
        assert r.is_allowed("tool_worker", "echo") is True
        assert r.is_allowed("tool_worker", "plan") is False
        assert r.is_allowed("supervisor", "plan") is True
        assert r.is_allowed("supervisor", "echo") is False

    def test_allowed_tools_returns_list(self) -> None:
        r = _registry({"tool_worker": ["a", "b"]})
        assert set(r.allowed_tools("tool_worker")) == {"a", "b"}

    def test_unknown_role_returns_empty_list(self) -> None:
        r = _registry({})
        assert r.allowed_tools("unknown_role") == []


class TestRetryConfig:
    def test_global_retry_returned_when_no_override(self) -> None:
        r = _registry({})
        cfg = r.retry_config("nonexistent_server")
        assert cfg.max_attempts == 3

    def test_per_server_retry_override(self) -> None:
        sv = MCPServerConfig(
            name="fast_server",
            transport="stdio",
            command="python",
            retry=RetryConfig(max_attempts=1),
        )
        r = _registry({}, servers=[sv])
        assert r.retry_config("fast_server").max_attempts == 1

    def test_server_without_retry_uses_global(self) -> None:
        sv = MCPServerConfig(name="plain", transport="stdio", command="python")
        r = _registry({}, servers=[sv])
        assert r.retry_config("plain").max_attempts == 3


class TestConnectionConfig:
    def test_stdio_connection_config(self) -> None:
        sv = MCPServerConfig(
            name="echo_stdio", transport="stdio", command="python", args=["server.py"]
        )
        r = _registry({}, servers=[sv])
        cfg = r.connection_config()
        assert cfg["echo_stdio"]["transport"] == "stdio"
        assert cfg["echo_stdio"]["command"] == "python"
        assert cfg["echo_stdio"]["args"] == ["server.py"]

    def test_http_connection_config(self) -> None:
        sv = MCPServerConfig(
            name="echo_http", transport="http", url="http://localhost:9000/mcp"
        )
        r = _registry({}, servers=[sv])
        cfg = r.connection_config()
        assert cfg["echo_http"]["transport"] == "streamable_http"
        assert cfg["echo_http"]["url"] == "http://localhost:9000/mcp"

    def test_subset_of_servers(self) -> None:
        svs = [
            MCPServerConfig(name="a", transport="stdio", command="x"),
            MCPServerConfig(name="b", transport="stdio", command="y"),
        ]
        r = _registry({}, servers=svs)
        cfg = r.connection_config(["a"])
        assert "a" in cfg
        assert "b" not in cfg


@pytest.mark.asyncio
async def test_mcp_client_raises_on_unauthorized() -> None:
    from unittest.mock import AsyncMock, patch

    from app.mcp.client import MCPClient, MCPUnauthorizedError

    r = _registry({"tool_worker": ["allowed.tool"]})
    client = MCPClient(r)

    # _write_tool_run hits DB — patch it out
    with patch.object(client, "_write_tool_run", new=AsyncMock()):
        with pytest.raises(MCPUnauthorizedError):
            await client.execute_tool(
                server_name="echo_stdio",
                tool_name="forbidden.tool",
                tool_input={"msg": "hi"},
                agent_role="tool_worker",
                task_id=uuid.uuid4(),
            )
