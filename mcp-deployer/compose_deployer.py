"""Deployer for stockpulse: runs it with Docker Compose and swaps its addons folder.

Only addons/ comes from the package (code an agent wrote, running inside the container). compose.yaml and Dockerfile
are copied from the trusted checkout of main. Before an upgrade the database is dumped, because upgrading an Odoo
module can change tables: going back to the old code alone would not be enough.
"""
from __future__ import annotations

import ast
import os
import shutil
import stat
import subprocess
import threading
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = "addons/stockpulse/__manifest__.py"
PROJECT = "stockpulse-live"
DB = "stockpulse"


@dataclass
class Config:
    runtime_dir: Path          # holds current/ and backups/
    package_dir: Path          # the only folder packages may come from
    checkout: Path             # trusted checkout: compose.yaml and Dockerfile
    app_port: int = 8070
    wait_timeout: int = 300

    @classmethod
    def from_env(cls) -> "Config":
        checkout = Path(os.environ.get("STOCKPULSE_REPO", ROOT / "stockpulse"))
        return cls(runtime_dir=ROOT / "runtime" / "stockpulse", package_dir=checkout / "dist", checkout=checkout,
                   app_port=int(os.environ.get("STOCKPULSE_PORT", "8070")))


class DeployError(Exception):
    pass


def read_version(root: Path) -> str | None:
    try:
        return ast.literal_eval((root / MANIFEST).read_text())["version"]
    except (OSError, ValueError, SyntaxError, KeyError):
        return None


class Deployer:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.current = cfg.runtime_dir / "current"
        self.backups = cfg.runtime_dir / "backups"
        self.base_url = f"http://127.0.0.1:{cfg.app_port}"
        self._lock = threading.Lock()
        self.backups.mkdir(parents=True, exist_ok=True)

    # ---------- helpers ----------
    def _compose(self, *args: str, input: bytes | None = None) -> bytes:
        env = {k: v for k, v in os.environ.items() if "TOKEN" not in k}
        env["STOCKPULSE_PORT"] = str(self.cfg.app_port)
        try:
            p = subprocess.run(["docker", "compose", "-p", PROJECT, *args], cwd=self.current, env=env, input=input,
                               capture_output=True, timeout=self.cfg.wait_timeout + 120)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise DeployError(f"docker compose {args[0]} failed: {e}")
        if p.returncode != 0:
            raise DeployError(f"docker compose {args[0]} failed: {p.stderr.decode(errors='replace')[-600:]}")
        return p.stdout

    def _running_version(self) -> str | None:
        try:
            return httpx.get(f"{self.base_url}/stockpulse/version", timeout=3).json().get("version")
        except Exception:
            return None

    def _up(self, expect: str) -> None:
        self._compose("up", "-d", "--build", "--force-recreate", "--wait", "--wait-timeout", str(self.cfg.wait_timeout))
        running = self._running_version()
        if running != expect:
            raise DeployError(f"app reports version {running}, expected {expect}")

    def _unpack(self, package_path: str) -> Path:
        """Check the package and unpack it into staging/. Raises DeployError without touching the running app."""
        package = Path(package_path).resolve()
        if package.parent != self.cfg.package_dir.resolve() or not package.is_file():
            raise DeployError(f"package must be a file in {self.cfg.package_dir}")
        staging = self.cfg.runtime_dir / "staging"
        shutil.rmtree(staging, ignore_errors=True)
        with zipfile.ZipFile(package) as z:
            for info in z.infolist():
                parts = Path(info.filename).parts
                if parts[:1] != ("addons",) or ".." in parts or stat.S_ISLNK(info.external_attr >> 16):
                    raise DeployError(f"unexpected entry in package: {info.filename}")
            z.extractall(staging)
        if read_version(staging) is None:
            raise DeployError(f"package has no readable {MANIFEST}")
        return staging

    def _install(self, addons_from: Path) -> None:
        """Put these addons and the trusted compose files into current/."""
        self.current.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(self.current / "addons", ignore_errors=True)
        shutil.copytree(addons_from / "addons", self.current / "addons")
        for name in ("compose.yaml", "Dockerfile"):
            shutil.copy2(self.cfg.checkout / name, self.current / name)

    def _backup(self) -> Path | None:
        version = read_version(self.current)
        if version is None:
            return None
        backup = self.backups / f"{datetime.now():%Y%m%d-%H%M%S-%f}-v{version}"
        self._compose("up", "-d", "--wait", "db")
        dump = self._compose("exec", "-T", "db", "pg_dump", "-U", "odoo", "-Fc", DB)
        shutil.copytree(self.current / "addons", backup / "addons")
        (backup / "db.dump").write_bytes(dump)
        return backup

    def _restore(self, backup: Path) -> str:
        version = read_version(backup)
        self._compose("stop", "odoo")
        self._compose("up", "-d", "--wait", "db")
        self._compose("exec", "-T", "db", "dropdb", "-U", "odoo", "--if-exists", "--force", DB)
        self._compose("exec", "-T", "db", "createdb", "-U", "odoo", DB)
        self._compose("exec", "-T", "db", "pg_restore", "-U", "odoo", "-d", DB, input=(backup / "db.dump").read_bytes())
        self._install(backup)
        self._up(version)
        return version

    # ---------- public operations ----------
    def status(self) -> dict:
        running = self._running_version()
        return {"running": running is not None, "running_version": running,
                "deployed_version": read_version(self.current), "url": self.base_url,
                "backups": sorted(p.name for p in self.backups.iterdir() if p.is_dir())}

    def stop(self) -> dict:
        with self._lock:
            if not self.current.exists():
                return {"stopped": False}
            self._compose("stop")
            return {"stopped": True}

    def restart(self) -> dict:
        with self._lock:
            version = read_version(self.current)
            if version is None:
                raise DeployError("nothing deployed yet")
            self._up(version)
            return {"started": True, "version": version}

    def apply_patch(self, package_path: str, fresh: bool = False) -> dict:
        """fresh=True deletes the database first (the pipeline's baseline)."""
        with self._lock:
            try:
                staging = self._unpack(package_path)
                old, new = read_version(self.current), read_version(staging)
                backup = None
                if fresh and self.current.exists():
                    self._compose("down", "-v")
                elif not fresh:
                    backup = self._backup()
            except (DeployError, zipfile.BadZipFile, OSError) as e:
                return {"ok": False, "stage": "validate", "error": str(e), "rolled_back": False}
            try:
                self._install(staging)
                self._up(new)
            except (DeployError, OSError) as e:
                if backup is None:
                    return {"ok": False, "stage": "start", "error": str(e), "rolled_back": False}
                try:
                    self._restore(backup)
                    backup.rename(backup.with_name("failed-" + backup.name))
                    return {"ok": False, "stage": "start", "error": str(e), "rolled_back": True, "running_version": old}
                except (DeployError, OSError) as e2:
                    return {"ok": False, "stage": "rollback", "error": f"{e}; rollback also failed: {e2}",
                            "rolled_back": True}
            return {"ok": True, "old_version": old, "new_version": new, "backup": backup.name if backup else None}

    def rollback(self) -> dict:
        with self._lock:
            candidates = sorted(p for p in self.backups.iterdir()
                                if p.is_dir() and not p.name.startswith(("failed-", "used-")))
            if not candidates:
                return {"ok": False, "error": "no backups available"}
            before = read_version(self.current)
            try:
                after = self._restore(candidates[-1])
            except (DeployError, OSError) as e:
                return {"ok": False, "error": str(e)}
            candidates[-1].rename(candidates[-1].with_name("used-" + candidates[-1].name))
            return {"ok": True, "from_version": before, "to_version": after}
