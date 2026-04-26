"""Minimal Streamable HTTP MCP server for testing (Phase 3).

Exposes a single echo tool over HTTP at /mcp.
In compose: service mcp_http, port 9000.
"""
import os

import uvicorn
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("echo-http")


@mcp.tool()
def echo(message: str) -> str:
    """Echo a message back with an http prefix."""
    return f"http:{message}"


if __name__ == "__main__":
    port = int(os.environ.get("MCP_HTTP_PORT", "9000"))
    app = mcp.streamable_http_app()
    uvicorn.run(app, host="0.0.0.0", port=port)
