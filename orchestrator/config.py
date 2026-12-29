"""Orchestrator configuration: paths, endpoints, secrets (from factory/.env), per-stage limits."""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from apps import APPS

FACTORY = Path(__file__).resolve().parent.parent
ROOT = FACTORY.parent   # holds factory/, mynews/ and runtime/ side by side
MYNEWS = Path(os.environ.get("MYNEWS_REPO", ROOT / "mynews"))


# Never handed to agents, their tests or the deployed app: those run code written from ticket text.
SECRET_ENV = ("GITHUB_TOKEN", "DEPLOYER_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "RAG_TOKEN")


def clean_env(keep: tuple[str, ...] = ()) -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in SECRET_ENV or k in keep}


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def _find_claude() -> list[str]:
    if os.environ.get("CLAUDE_BIN"):
        return [os.environ["CLAUDE_BIN"]]
    found = shutil.which("claude")
    if found:
        return [found]
    local = Path.home() / ".local" / "bin" / "claude"
    if local.exists():
        return [str(local)]
    raise RuntimeError("claude CLI not found; set CLAUDE_BIN in factory/.env")


@dataclass
class Config:
    factory: Path = FACTORY
    app: object = APPS["mynews"]                            # see apps.py
    app_repo: Path = MYNEWS                                 # dev checkout (source of the clone URL, venv, dist/)
    rag_url: str = "http://127.0.0.1:8766/mcp"              # rag-service
    rag_token: str = ""
    python: str = str(MYNEWS / ".venv" / "bin" / "python")  # has pytest + httpx + app deps
    package_dir: Path = MYNEWS / "dist"                     # the only dir the deployer accepts packages from
    app_url: str = "http://127.0.0.1:8000"
    deployer_url: str = "http://127.0.0.1:8765/mcp"
    deployer_token: str = ""
    state_dir: Path = FACTORY / "orchestrator" / "state"
    prompts_dir: Path = FACTORY / "orchestrator" / "prompts"
    history_file: Path = ROOT / "runtime" / "history.jsonl"   # one line per run, shown by the console
    claude_cmd: list[str] = field(default_factory=list)
    assignee: str = "israserg-bot"             # GitHub account that owns the tickets the pipeline works on
    todo_status: str = "Backlog"               # the pipeline takes the oldest ticket in this status
    review_status: str = "In Review"           # a pull request is open; a human merges it
    broken_status: str = "Broken Issue"        # where tickets go when they cannot be implemented
    feed_domain: str = "tldr.tech"             # the only web domain the intake agent may read (WebFetch)
    # model per stage: analysis and coding need the stronger one, deploy/close are mechanical
    models: dict = field(default_factory=lambda: {
        "intake": "sonnet", "implement": "sonnet", "deploy": "haiku", "close": "haiku"})
    # per-stage safety limits: (max_turns, max_budget_usd, timeout_seconds)
    limits: dict = field(default_factory=lambda: {
        "intake": (20, 1.0, 600),
        "implement": (60, 5.0, 1500),
        "deploy": (10, 0.5, 300),
        "close": (10, 0.5, 300),
    })

    @classmethod
    def load(cls, app_name: str | None = None) -> "Config":
        load_dotenv(FACTORY / ".env")
        load_dotenv(FACTORY / "rag-service" / ".env")
        app = APPS[app_name or os.environ.get("PIPELINE_APP", "mynews")]
        cfg = cls(app=app, deployer_token=os.environ.get("DEPLOYER_TOKEN", ""),
                  rag_token=os.environ.get("RAG_TOKEN", ""))
        if app.name != "mynews":   # MyNews keeps the defaults above
            cfg.app_repo = Path(os.environ.get(f"{app.name.upper()}_REPO", ROOT / app.name))
            cfg.python = str(cfg.app_repo / ".venv" / "bin" / "python")
            cfg.package_dir = cfg.app_repo / "dist"
            cfg.app_url, cfg.deployer_url = app.app_url, app.deployer_url
            cfg.prompts_dir = cfg.prompts_dir / app.name
            os.environ["GITHUB_REPO"] = app.name   # read by the GitHub client here and in the MCP server
        cfg.assignee = os.environ.get("GITHUB_ASSIGNEE", cfg.assignee)
        cfg.broken_status = os.environ.get("GITHUB_BROKEN_STATUS", cfg.broken_status)
        if os.environ.get("RUNTIME_DIR"):
            cfg.history_file = Path(os.environ["RUNTIME_DIR"]) / "history.jsonl"
        cfg.claude_cmd = _find_claude()
        return cfg
