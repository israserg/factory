"""MCP server (streamable HTTP, long-running): search the Odoo source that stockpulse runs on.

Listens on port 8766. Clients must send:  Authorization: Bearer <RAG_TOKEN>   (GET /health needs no token)
"""
import hmac
import os
import pathlib

import uvicorn
from mcp.server.mcpserver import MCPServer

from search import Index

SOURCE = (pathlib.Path(__file__).parent / "source").resolve()
index = Index()
mcp = MCPServer("odoo-code-search", instructions=(
    "Search and read the source of the Odoo 19.0 modules that the stockpulse app builds on "
    "(Inventory and its dependencies, without base, web and mail; no tests). Use search_code first, "
    "then read_source to see more of a file."))


@mcp.tool()
def search_code(query: str, limit: int = 8) -> list[dict]:
    """Find the Odoo code most relevant to a question or a ticket text. Returns path, first line and text."""
    return index.search(query, max(1, min(limit, 20)))


@mcp.tool()
def read_source(path: str, start: int = 1, lines: int = 80) -> str:
    """Read part of a file that search_code returned, for example path='stock/models/stock_move.py'."""
    file = (SOURCE / path).resolve()
    if not file.is_relative_to(SOURCE) or not file.is_file():
        raise ValueError(f"no such file in the index: {path}")
    start = max(1, start)
    text = file.read_text(errors="ignore").splitlines()[start - 1:start - 1 + max(1, min(lines, 400))]
    return "\n".join(f"{n}\t{line}" for n, line in enumerate(text, start))


class Guard:
    """Answer /health, and reject other requests without the shared secret."""

    def __init__(self, app, token: str):
        self.app, self.expected = app, f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            health = scope["path"] == "/health"
            given = dict(scope["headers"]).get(b"authorization", b"")
            if health or not hmac.compare_digest(given, self.expected):
                await send({"type": "http.response.start", "status": 200 if health else 401,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"ok" if health else b"unauthorized"})
                return
        await self.app(scope, receive, send)


if __name__ == "__main__":
    token = os.environ.get("RAG_TOKEN")
    if not token:
        raise SystemExit("RAG_TOKEN is not set")
    app = Guard(mcp.streamable_http_app(stateless_http=True, json_response=True), token)
    # 0.0.0.0 inside the container; compose publishes the port on the host's 127.0.0.1 only.
    uvicorn.run(app, host="0.0.0.0", port=8766)
