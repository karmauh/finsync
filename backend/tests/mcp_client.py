import asyncio
import json
from typing import Any

from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent


def call(server: MCPServer, name: str, arguments: dict[str, Any] | None = None) -> CallToolResult:
    async def run() -> CallToolResult:
        async with Client(server) as client:
            return await client.call_tool(name, arguments or {})

    return asyncio.run(run())


def tool_names(server: MCPServer) -> list[str]:
    async def run() -> list[str]:
        async with Client(server) as client:
            listing = await client.list_tools()
            return sorted(tool.name for tool in listing.tools)

    return asyncio.run(run())


def text(result: CallToolResult) -> str:
    return "".join(item.text for item in result.content if isinstance(item, TextContent))


def outcome(result: CallToolResult) -> tuple[bool, Any]:
    if result.is_error:
        return True, text(result)
    return False, json.loads(text(result))


def server_instructions(server: MCPServer) -> str | None:
    async def run() -> str | None:
        async with Client(server) as client:
            return client.instructions

    return asyncio.run(run())
