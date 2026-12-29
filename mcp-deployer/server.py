"""MCP server (streamable HTTP, long-running) that patches and restarts the local mynews app.

Run:  python server.py   (listens on 127.0.0.1:DEPLOYER_PORT, default 8765; needs DEPLOYER_TOKEN)
Clients must send:  Authorization: Bearer <DEPLOYER_TOKEN>
"""
import hmac
import os
import sys
from pathlib import Path

import uvicorn
from mcp.server.mcpserver import MCPServer



def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


load_dotenv(Path(__file__).resolve().parent.parent / ".env")

APP = sys.argv[1] if len(sys.argv) > 1 else "mynews"
if APP == "stockpulse":
    from compose_deployer import Config, Deployer, DeployError
    DEFAULT_PORT = "8767"
else:
    from deployer import Config, Deployer, DeployError
    DEFAULT_PORT = "8765"

deployer = Deployer(Config.from_env())

mcp = MCPServer(
    f"{APP}-deployer",
    instructions=(f"Deploys new builds of the local '{APP}' app. Use get_status first. "
                  f"apply_patch takes the absolute path of a {APP}-<version>.zip package; it swaps the code, "
                  "restarts the app, verifies the version, and automatically rolls back on failure."),
)


@mcp.tool()
def get_status() -> dict:
    """Is the app running, which version is running/deployed, and which backups exist."""
    return deployer.status()


def apply_patch(package_path: str) -> dict:
    """Replace the app's code with the given zip package, start it, verify health + version.
    Rolls back to the previous version if the new one fails to start. Returns ok=true/false with details."""
    return deployer.apply_patch(package_path)


def apply_patch_stockpulse(package_path: str, fresh: bool = False) -> dict:
    """Replace the app's code with the given zip package, upgrade the module and verify the version. Rolls back code
    and database if it fails. fresh=true deletes the database first; use it only when asked to."""
    return deployer.apply_patch(package_path, fresh=fresh)


mcp.tool(name="apply_patch")(apply_patch_stockpulse if APP == "stockpulse" else apply_patch)


@mcp.tool()
def restart() -> dict:
    """Restart the currently deployed version."""
    try:
        return deployer.restart()
    except DeployError as e:
        return {"ok": False, "error": str(e)}


@mcp.tool()
def rollback() -> dict:
    """Restore the most recent backup (the version before the last successful patch) and restart."""
    return deployer.rollback()


class BearerAuth:
    """Minimal ASGI middleware: reject requests without the shared secret."""

    def __init__(self, app, token: str):
        self.app, self.expected = app, f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            given = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(given, self.expected):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"unauthorized"})
                return
        await self.app(scope, receive, send)


if __name__ == "__main__":
    token = os.environ.get("DEPLOYER_TOKEN")
    if not token:
        raise SystemExit("DEPLOYER_TOKEN is not set (put it in factory/.env)")
    app = BearerAuth(mcp.streamable_http_app(stateless_http=True, json_response=True), token)
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get(f"DEPLOYER_PORT_{APP.upper()}", DEFAULT_PORT)))
