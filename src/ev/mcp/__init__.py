"""MCP (Model Context Protocol) layer for EV."""

from ev.mcp.client import MCPClient
from ev.mcp.protocol import MCPError, MCPNotification, MCPRequest, MCPResponse
from ev.mcp.server import MCPServer
from ev.mcp.transport import (
    InProcessTransport,
    MCPTransport,
    SSETransport,
    StdioTransport,
    StreamableHTTPTransport,
)

__all__ = [
    "MCPClient",
    "MCPError",
    "MCPNotification",
    "MCPRequest",
    "MCPResponse",
    "MCPServer",
    "MCPTransport",
    "InProcessTransport",
    "SSETransport",
    "StdioTransport",
    "StreamableHTTPTransport",
]
