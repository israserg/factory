"""The stockpulse app and its deployer's package checks (no Docker, no network)."""
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import stages
from apps import APPS
from claude_stage import StageFailure
from config import FACTORY, Config

sys.path.insert(0, str(FACTORY / "mcp-deployer"))
import compose_deployer  # noqa: E402

STOCKPULSE = APPS["stockpulse"]


def module(root: Path, version="19.0.1.2.0") -> Path:
    folder = root / "addons" / "stockpulse"
    folder.mkdir(parents=True)
    (folder / "__manifest__.py").write_text(f'{{"name": "x", "version": "{version}"}}')
    return root


def deployer(tmp_path):
    return compose_deployer.Deployer(compose_deployer.Config(
        runtime_dir=tmp_path / "runtime", package_dir=tmp_path / "work" / "dist", checkout=tmp_path))


def test_package_holds_only_the_addons(tmp_path):
    work = module(tmp_path / "work")
    (work / "compose.yaml").write_text("services: {}")
    package = STOCKPULSE.build_package(work)
    assert package.name == "stockpulse-19.0.1.2.0.zip"
    assert zipfile.ZipFile(package).namelist() == ["addons/stockpulse/__manifest__.py"]
    assert compose_deployer.read_version(deployer(tmp_path)._unpack(str(package))) == "19.0.1.2.0"


def test_a_version_that_is_not_odoo_style_is_refused(tmp_path):
    with pytest.raises(ValueError, match="19.0.x.y.z"):
        STOCKPULSE.build_package(module(tmp_path, "../../etc"))


@pytest.mark.parametrize("entry", ["compose.yaml", "addons/../compose.yaml", "/etc/passwd"])
def test_deployer_refuses_entries_outside_addons(tmp_path, entry):
    package = module(tmp_path / "work") / "dist" / "p.zip"
    package.parent.mkdir()
    with zipfile.ZipFile(package, "w") as z:
        z.writestr(entry, "x")
    result = deployer(tmp_path).apply_patch(str(package))
    assert result["ok"] is False and "unexpected entry" in result["error"]


def test_deployer_refuses_a_package_from_another_folder(tmp_path):
    (tmp_path / "other.zip").write_text("x")
    assert "must be a file in" in deployer(tmp_path).apply_patch(str(tmp_path / "other.zip"))["error"]


def test_loading_stockpulse_switches_repo_urls_and_prompts(monkeypatch):
    monkeypatch.setenv("GITHUB_REPO", "mynews")            # restored afterwards
    monkeypatch.setenv("CLAUDE_BIN", "claude")
    cfg = Config.load("stockpulse")
    assert cfg.app_repo.name == "stockpulse" and cfg.app_url.endswith(":8070") and cfg.deployer_url.endswith(":8767/mcp")
    assert cfg.prompts_dir.name == "stockpulse"


def test_stockpulse_prompts_render_with_the_code_found(tmp_path):
    cfg = Config(app=STOCKPULSE, prompts_dir=Config.prompts_dir / "stockpulse")
    text = stages.render(cfg, "intake", todo_status="Backlog", candidate="GH-1", mode_note="m", unclear_action="u",
                         ready_action="r", protected="x", code_context="FOUND {{not a placeholder}}")
    assert "FOUND {{not a placeholder}}" in text and "search_code" in text
    assert "scripts/test_local.py" in stages.render(cfg, "implement", branch="b", python="p", instructions="i")


def test_unpushed_commits_on_main_stop_the_run(tmp_path):
    def run(*args, cwd=tmp_path):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd,
                       check=True, capture_output=True)

    dev = tmp_path / "dev"
    run("init", "-q", "--bare", "-b", "main", "origin.git")
    run("init", "-q", "-b", "main", "dev")
    cfg = Config(app=STOCKPULSE, app_repo=dev)
    run("commit", "-q", "--allow-empty", "-m", "one", cwd=dev)
    stages.check_pushed(cfg)                                  # no origin: nothing to compare with
    run("remote", "add", "origin", str(tmp_path / "origin.git"), cwd=dev)
    run("push", "-q", "origin", "main", cwd=dev)
    stages.check_pushed(cfg)
    run("commit", "-q", "--allow-empty", "-m", "two", cwd=dev)
    with pytest.raises(StageFailure, match="1 commit.*not on GitHub"):
        stages.check_pushed(cfg)
