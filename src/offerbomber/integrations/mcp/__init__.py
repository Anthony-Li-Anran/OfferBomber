"""Model Context Protocol (MCP) stdio integration for OfferBomber v1.0."""

from .server import create_server, main
from .toolkit import TOOL_NAMES, McpToolkit

__all__ = ["TOOL_NAMES", "McpToolkit", "create_server", "main"]
