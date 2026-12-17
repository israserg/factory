"""GitHub Projects MCP server (stdio, started on demand by the Claude CLI).

The token comes from the environment or factory/.env (GITHUB_TOKEN).
IMPORTANT: stdio transport uses stdout for the protocol, so never print() here; log to stderr.
"""
import os
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from github_client import GitHub


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


load_dotenv(Path(__file__).resolve().parent.parent / ".env")

mcp = MCPServer(
    "github",
    instructions=("Tickets are GitHub issues on one project board, keys like GH-4. Statuses: 'Backlog', "
                  "'In Progress', 'In Review', 'Done', 'Broken Issue'. Typical flow: list_todo -> get_issue -> "
                  "transition_issue(key, 'In Progress') -> ... -> add_comment -> transition_issue(key, 'Done')."),
)

_github: GitHub | None = None


def github() -> GitHub:
    global _github
    if _github is None:
        _github = GitHub.from_env()
    return _github


@mcp.tool()
def list_todo(status: str = "Backlog", limit: int = 20) -> list[dict]:
    """List open tickets in the given status (default 'Backlog'), oldest first."""
    return github().list_issues(status, limit)


@mcp.tool()
def get_issue(key: str) -> dict:
    """Get one ticket: title, status, labels, assignees, description, comments and the board's statuses.
    Example key: GH-4."""
    return github().get_issue(key)


@mcp.tool()
def transition_issue(key: str, to_status: str) -> dict:
    """Move a ticket to another status by name, e.g. 'In Progress' or 'Done'. Returns the old and new status."""
    return github().transition(key, to_status)


@mcp.tool()
def add_comment(key: str, text: str) -> dict:
    """Add a comment (markdown) to a ticket. The repository is public."""
    return github().add_comment(key, text)


if __name__ == "__main__":
    print("github MCP server starting (stdio)", file=sys.stderr)
    mcp.run("stdio")
