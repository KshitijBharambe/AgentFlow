"""Minimal stdio MCP server for local testing (Phase 3).

Run with: python mcp_servers/echo_stdio.py
Used as a stdio transport target in MCPRegistry config.
"""
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("echo-stdio")


@mcp.tool()
def echo(message: str) -> str:
    """Echo a message back with a stdio prefix."""
    return f"stdio:{message}"


if __name__ == "__main__":
    mcp.run()
