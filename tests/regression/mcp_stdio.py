"""Exercise MCP initialization and tool calls with an isolated HTTP fixture."""
import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class Gateway(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *_args):
        pass

    def do_GET(self):
        route = urlsplit(self.path)
        assert route.path == "/mcp/portfolio"
        assert self.headers["Authorization"] == "Bearer mcp-fixture-token"
        parameters = parse_qs(route.query)
        self.requests.append(parameters)
        response = json.dumps({"operation": parameters["operation"][0], "rows": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(response)


async def check(server):
    root = Path(__file__).resolve().parents[2]
    params = StdioServerParameters(command=sys.executable, args=[str(root / "integrations/mcp/server.py")],
                                   env={**os.environ, "TZAGENT_URL": f"http://127.0.0.1:{server.server_port}",
                                        "TZAGENT_MCP_TOKEN": "mcp-fixture-token"})
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        listed = await session.list_tools()
        assert {tool.name for tool in listed.tools} == {
            "portfolio_top_weights", "portfolio_missing_quotes", "portfolio_industry_summary",
        }
        assert all(tool.annotations and tool.annotations.readOnlyHint for tool in listed.tools)
        for tool, expected, arguments in (
            ("portfolio_top_weights", "top_weights", {"limit": 2}),
            ("portfolio_missing_quotes", "missing_quotes", {}),
            ("portfolio_industry_summary", "industry_summary", {}),
        ):
            reply = await session.call_tool(tool, arguments=arguments)
            assert not reply.isError and reply.structuredContent["operation"] == expected, reply
        invalid = await session.call_tool("portfolio_top_weights", arguments={"limit": 21})
        assert invalid.isError
    assert len(Gateway.requests) == 3 and Gateway.requests[0]["limit"] == ["2"]


with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        asyncio.run(check(server))
    finally:
        server.shutdown()
        thread.join()

print("PASS MCP stdio handshake, tool discovery, three read-only calls and input bounds")
