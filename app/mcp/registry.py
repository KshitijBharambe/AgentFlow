from __future__ import annotations

from typing import Any

from app.config import MCPServerConfig, RetryConfig, Settings, get_settings


class MCPRegistry:
    """Holds server configs and per-agent tool allowlists.

    An absent allowlist entry means the agent role can call any tool.
    An empty list means the role is blocked from all tools.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        s = settings or get_settings()
        self._servers: dict[str, MCPServerConfig] = {sv.name: sv for sv in s.mcp_servers}
        self._allowlists: dict[str, list[str]] = dict(s.mcp_allowlists)
        self._global_retry: RetryConfig = s.retry

    # ------------------------------------------------------------------
    # Query API
    # ------------------------------------------------------------------

    def server_names(self) -> list[str]:
        return list(self._servers.keys())

    def is_allowed(self, agent_role: str, tool_name: str) -> bool:
        if agent_role not in self._allowlists:
            return True
        return tool_name in self._allowlists[agent_role]

    def allowed_tools(self, agent_role: str) -> list[str]:
        return list(self._allowlists.get(agent_role, []))

    def retry_config(self, server_name: str) -> RetryConfig:
        sv = self._servers.get(server_name)
        if sv and sv.retry is not None:
            return sv.retry
        return self._global_retry

    # ------------------------------------------------------------------
    # MultiServerMCPClient connection dict
    # ------------------------------------------------------------------

    def connection_config(self, server_names: list[str] | None = None) -> dict[str, Any]:
        """Return connection config suitable for MultiServerMCPClient."""
        servers = server_names or list(self._servers)
        cfg: dict[str, Any] = {}
        for name in servers:
            sv = self._servers.get(name)
            if sv is None:
                continue
            if sv.transport == "stdio":
                entry: dict[str, Any] = {
                    "transport": "stdio",
                    "command": sv.command,
                    "args": sv.args,
                }
                if sv.env:
                    entry["env"] = sv.env
            else:
                entry = {
                    "transport": "streamable_http",
                    "url": sv.url,
                }
            cfg[name] = entry
        return cfg
