"""Orchestrator configuration: paths, endpoints, secrets (from factory/.env), per-stage limits."""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

FACTORY = Path(__file__).resolve().parent.parent
ROOT = FACTORY.parent   # holds factory/, mynews/ and runtime/ side by side
MYNEWS = Path(os.environ.get("MYNEWS_REPO", ROOT / "mynews"))


# Never handed to agents, their tests or the deployed app: those run code written from ticket text.
SECRET_ENV = ("GITHUB_TOKEN", "DEPLOYER_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")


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
    mynews_repo: Path = MYNEWS                              # dev checkout (source of the clone URL, venv, dist/)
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
    def load(cls) -> "Config":
        load_dotenv(FACTORY / ".env")
        cfg = cls(deployer_token=os.environ.get("DEPLOYER_TOKEN", ""))
        cfg.assignee = os.environ.get("GITHUB_ASSIGNEE", cfg.assignee)
        cfg.broken_status = os.environ.get("GITHUB_BROKEN_STATUS", cfg.broken_status)
        if os.environ.get("RUNTIME_DIR"):
            cfg.history_file = Path(os.environ["RUNTIME_DIR"]) / "history.jsonl"
        cfg.claude_cmd = _find_claude()
        return cfg
