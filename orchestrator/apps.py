"""What differs between the applications the pipeline can work on. Choose with --app or PIPELINE_APP."""
from __future__ import annotations

import ast
import re
import zipfile
from pathlib import Path


class MyNews:
    name = "mynews"
    app_url = "http://127.0.0.1:8000"
    version_path = "/version"
    deployer_url = "http://127.0.0.1:8765/mcp"
    deployer_start = "scripts/start-deployer.sh"
    protected = (".github/", "scripts/", "ci/offline_app.py")
    test_folders = ("tests",)              # what is needed to collect the tests of an older commit
    uses_rag = False
    baseline_args: dict = {}

    def version(self, root: Path) -> str:
        return (root / "VERSION").read_text().strip()

    def offline_test(self, python: str, work: Path) -> tuple[list[str], dict]:
        """Command and extra environment for the check against CI's sample data."""
        return [python, "scripts/test_local.py", "-q", "-p", "no:cacheprovider"], {"MYNEWS_OFFLINE": "1"}


class Stockpulse:
    name = "stockpulse"
    app_url = "http://127.0.0.1:8070"      # 8069 stays free for the development stack
    version_path = "/stockpulse/version"
    deployer_url = "http://127.0.0.1:8767/mcp"
    deployer_start = "scripts/start-deployer.sh stockpulse"
    # compose.yaml and Dockerfile decide what runs on this machine, so the agent may not change them.
    protected = (".github/", "scripts/", "compose.yaml", "Dockerfile")
    test_folders = ("tests", "scripts")    # tests/conftest.py imports the client from scripts/
    uses_rag = True
    baseline_args = {"fresh": True}        # the old app starts on an empty database every run
    MANIFEST = "addons/stockpulse/__manifest__.py"

    def version(self, root: Path) -> str:
        return ast.literal_eval((root / self.MANIFEST).read_text())["version"]

    def offline_test(self, python: str, work: Path) -> tuple[list[str], dict]:
        return [python, "scripts/test_local.py", "-q", "-p", "no:cacheprovider"], {}

    def build_package(self, work: Path) -> Path:
        """dist/stockpulse-<version>.zip with the addons folder. Built by the pipeline, not by the agent."""
        version = self.version(work)
        if not re.fullmatch(r"19\.0(\.\d+){3}", version):
            raise ValueError(f"manifest version must look like 19.0.x.y.z, not {version!r}")
        package = work / "dist" / f"stockpulse-{version}.zip"
        package.parent.mkdir(exist_ok=True)
        with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as z:
            for file in sorted((work / "addons").rglob("*")):
                if file.is_file() and not file.is_symlink() and "__pycache__" not in file.parts:
                    z.write(file, file.relative_to(work).as_posix())
        return package


APPS = {app.name: app for app in (MyNews(), Stockpulse())}
