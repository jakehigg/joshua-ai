"""A stdio MCP server shaped like the developer addon, for the gateway tests.

It exposes the two tools that name a repository, ``develop`` and ``rework``,
and each one answers as the addon does: ``task_id``, ``status``, and the
``repo`` it got. The repository check of the gateway stands in front of them,
so a test sees what reached the server and what the session got back. Run it
over stdio: ``python developer_server.py``.
"""

from __future__ import annotations

import json

import anyio
import mcp_types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

_REPO = {"type": "object", "properties": {"repo": {"type": "string"}}, "required": ["repo"]}

TOOLS = [
    types.Tool(
        name="develop",
        description="Start a coding task on a repository.",
        input_schema=_REPO,
    ),
    types.Tool(
        name="rework",
        description="Apply review feedback to a pull request.",
        input_schema=_REPO,
    ),
]


async def on_list_tools(ctx, params):
    return types.ListToolsResult(tools=TOOLS)


async def on_call_tool(ctx, params):
    if params.name in ("develop", "rework"):
        reply = {
            "task_id": "t1",
            "status": "queued",
            "repo": (params.arguments or {}).get("repo", ""),
        }
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(reply))]
        )
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=f"unknown tool: {params.name}")],
        is_error=True,
    )


async def main() -> None:
    server = Server("developer", on_list_tools=on_list_tools, on_call_tool=on_call_tool)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    anyio.run(main)
