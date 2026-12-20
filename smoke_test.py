"""Call the running server the way Claude would.

    python smoke_test.py                       # local server, lists tools
    python smoke_test.py --call list_courses   # also calls one tool
    python smoke_test.py --url https://<app>.up.railway.app

Reads MCP_AUTH_TOKEN from .env and puts it in the path: <url>/<secret>/mcp
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os

from dotenv import load_dotenv
from mcp import Client


async def main() -> None:
    load_dotenv()
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:8000")
    p.add_argument("--call", help="tool name to call")
    p.add_argument("--args", default="{}", help="JSON arguments for --call")
    a = p.parse_args()
    endpoint = f"{a.url.rstrip('/')}/{os.environ['MCP_AUTH_TOKEN']}/mcp"

    async with Client(endpoint) as client:
        tools = await client.list_tools()
        print("tools:", ", ".join(t.name for t in tools.tools))
        if a.call:
            result = await client.call_tool(a.call, json.loads(a.args))
            for block in result.content:
                print(getattr(block, "text", block))


if __name__ == "__main__":
    asyncio.run(main())
