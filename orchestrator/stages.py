"""The 7 pipeline stages.

Agent stages (1 intake, 2 implement, 4 deploy, 7 close) call `claude -p`; after each one we re-check the outcome
ourselves (ticket status, files, /version) instead of trusting the agent's report. Stages 3, 5, 6 are plain code.
Each stage takes (ctx, cfg, run_dir, log) and either returns normally, returns "stop" (graceful end),
or raises StageFailure.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx

from claude_stage import StageFailure, check_login, run_claude
from config import FACTORY, Config, clean_env

sys.path.insert(0, str(FACTORY / "github-mcp"))
from github_client import GitHub, GitHubError  # noqa: E402

COAUTHOR = "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"


# ---------------------------------------------------------------- helpers
def render(cfg: Config, name: str, /, **values) -> str:
    text = (cfg.prompts_dir / f"{name}.md").read_text(encoding="utf-8")
    # Check and fill the TEMPLATE in one pass: inserted values (ticket text, instructions) may contain {{...}}
    # of their own, which must reach the agent unchanged.
    left = [k for k in re.findall(r"\{\{(\w+)\}\}", text) if k not in values]
    if left:
        raise RuntimeError(f"prompt {name}: unfilled placeholders {left}")
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(values[m.group(1)]), text)


def sh(cmd: list[str], cwd: Path, check: bool = True, env: dict | None = None) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       env={**clean_env(), **(env or {})})
    if check and p.returncode != 0:
        raise StageFailure(f"command failed ({p.returncode}): {' '.join(cmd)}\n{(p.stderr or p.stdout)[-600:]}")
    return p


def git(cwd: Path, *args: str, check: bool = True) -> str:
    return sh(["git", *args], cwd, check).stdout.strip()


def github_client() -> GitHub:
    return GitHub.from_env()


def mcp_call(url: str, token: str, tool: str, arguments: dict, timeout: int) -> httpx.Response:
    """One tool call to a stateless MCP server over HTTP."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    return httpx.post(url, json=body, timeout=timeout, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"})


def rag_search(cfg: Config, query: str, limit: int = 8) -> list[dict]:
    """The Odoo code most relevant to `query`: [{path, line, text}]."""
    try:
        r = mcp_call(cfg.rag_url, cfg.rag_token, "search_code", {"query": query, "limit": limit}, 60)
    except httpx.HTTPError as e:
        raise StageFailure(f"RAG service unreachable at {cfg.rag_url}: {e} "
                           "(start it with: docker compose up -d in factory/rag-service)")
    if r.status_code != 200:
        raise StageFailure(f"RAG service returned HTTP {r.status_code}")
    res = r.json().get("result", {})
    if res.get("isError"):
        raise StageFailure(f"RAG search failed: {res.get('content')}")
    return res["structuredContent"]["result"]


def code_context(cfg: Config, issue: dict, run_dir: Path, log) -> str:
    """Search with the ticket's text and keep what was found in the run folder."""
    query = "\n".join([issue["summary"], issue.get("description", "")] + [c["text"] for c in issue.get("comments", [])])
    hits = rag_search(cfg, query)
    text = "\n\n".join(f"### {h['path']}:{h['line']}\n```\n{h['text'].rstrip()}\n```" for h in hits)
    (run_dir / "rag.md").write_text(f"Query:\n\n{query}\n\n{text}\n", encoding="utf-8")
    log(f"RAG: {len(hits)} pieces of Odoo code: {', '.join(h['path'] for h in hits[:4])}, ...")
    return text


def deployer_call(cfg: Config, tool: str, arguments: dict | None = None) -> dict:
    """Call a deployer MCP tool directly (JSON-RPC over HTTP; the server is stateless)."""
    try:
        r = mcp_call(cfg.deployer_url, cfg.deployer_token, tool, arguments or {}, 900)
    except httpx.HTTPError as e:
        raise StageFailure(f"deployer unreachable at {cfg.deployer_url}: {e} "
                           f"(start it with {cfg.app.deployer_start})")
    if r.status_code != 200:
        raise StageFailure(f"deployer returned HTTP {r.status_code}")
    res = r.json().get("result", {})
    if res.get("isError"):
        raise StageFailure(f"deployer tool {tool} error: {res.get('content')}")
    return json.loads(res["content"][0]["text"])


def app_version(cfg: Config) -> str | None:
    try:
        return httpx.get(cfg.app_url + cfg.app.version_path, timeout=5).json().get("version")
    except Exception:
        return None


def parse_pytest(output: str, exit_code: int) -> dict:
    failed = re.findall(r"^FAILED (\S+?)::(\S+)", output, flags=re.M)
    m_pass = re.search(r"(\d+) passed", output)
    m_fail = re.search(r"(\d+) failed", output)
    return {"exit_code": exit_code,
            "passed": int(m_pass.group(1)) if m_pass else 0,
            "failed": int(m_fail.group(1)) if m_fail else 0,
            "failed_tests": [f"{f}::{n}" for f, n in failed],
            "failed_files": sorted({f.replace("\\", "/") for f, _ in failed})}


def collect_test_ids(cfg: Config, tests_dir: Path) -> set[str]:
    """Every test id pytest finds in a tests folder, without running anything."""
    p = sh([cfg.python, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
           "--rootdir", ".", "-c", "/dev/null", "tests"],   # ids relative to the folder, whatever ini lies above it
           tests_dir.parent, check=False, env={"BASE_URL": cfg.app_url})
    ids = {line.strip() for line in (p.stdout or "").splitlines() if "::" in line}
    if p.returncode not in (0, 5) or (p.returncode == 0 and not ids):
        raise StageFailure(f"pytest could not collect the tests in {tests_dir}: {((p.stdout or '') + (p.stderr or ''))[-300:]}")
    return ids


def new_test_ids(cfg: Config, work: Path, base_head: str, scratch: Path) -> list[str]:
    """Tests that exist now but not at the base commit (renamed or moved ones count as new)."""
    base = scratch / "base_tests"
    shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True)
    tar = subprocess.run(["git", "archive", base_head, *cfg.app.test_folders], cwd=work, capture_output=True,
                         check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(base)], input=tar, check=True)
    return sorted(collect_test_ids(cfg, work / "tests") - collect_test_ids(cfg, base / "tests"))


def run_tests(cfg: Config, ctx: dict, run_dir: Path, label: str) -> dict:
    p = sh([cfg.python, "-m", "pytest", "-q", "-rf", "--tb=line", "-p", "no:cacheprovider", "tests"],
           Path(ctx["work_dir"]), check=False, env={"BASE_URL": cfg.app_url})
    out = (p.stdout or "") + (p.stderr or "")
    (run_dir / f"{label}.txt").write_text(out, encoding="utf-8")
    return parse_pytest(out, p.returncode)


def instructions_text(ctx: dict, run_dir: Path) -> str:
    return (run_dir / "instructions.md").read_text(encoding="utf-8")


def sync_dev_checkout(cfg: Config, log) -> None:
    """Fast-forward the dev checkout (intake reads its code); pull requests are merged on GitHub."""
    dev = cfg.app_repo
    if sh(["git", "rev-parse", "--abbrev-ref", "HEAD"], dev, check=False).stdout.strip() != "main" \
            or sh(["git", "status", "--porcelain"], dev, check=False).stdout.strip():
        raise StageFailure(f"{dev} must be a clean checkout of main (intake reads it and would plan against old code); "
                           "switch it back to main, then run again. The ticket was not touched.")
    if sh(["git", "pull", "-q", "--ff-only"], dev, check=False).returncode != 0:
        raise StageFailure(f"could not fast-forward {dev} from origin; the ticket was not touched.")


# ---------------------------------------------------------------- 1. intake
# All of these must be true, or the ticket is not implemented (checked here, not left to the agent's `outcome`).
INTAKE_CHECKS = {
    "names_a_change": "the ticket does not say what to change",
    "expected_result_clear": "the ticket does not say what the result should be",
    "testable": "the result cannot be checked by an HTTP test against the running app",
    "allowed_files": "it needs changes to protected files, which only a person may make",
}
INTAKE_SCHEMA = {
    "type": "object",
    "properties": {
        "outcome": {"type": "string", "enum": ["ready", "unclear", "no_tasks"]},
        "issue_key": {"type": "string"}, "title": {"type": "string"},
        "instructions_md": {"type": "string"}, "reason": {"type": "string"},
        "understanding": {"type": "string"},
        "checks": {"type": "object", "properties": {k: {"type": "boolean"} for k in INTAKE_CHECKS},
                   "required": list(INTAKE_CHECKS)},
        "assumptions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["outcome", "issue_key", "title", "instructions_md", "assumptions", "reason",
                 "understanding", "checks"],
}


def intake(ctx, cfg, run_dir, log):
    dry = ctx["dry_run"]
    try:  # read-only: which ticket will the agent take? (the oldest in the to-do status)
        gh = github_client()
        waiting = gh.list_issues(cfg.review_status)
        if waiting:   # the next change must start from a main that contains the previous one
            ctx["stop_reason"] = f"{waiting[0]['key']} is waiting for review; merge or close its pull request first"
            return "stop"
        todo = gh.list_issues(cfg.todo_status)
    except GitHubError as e:
        raise StageFailure(f"cannot read the GitHub board: {e}")
    if not todo:
        ctx["stop_reason"] = f"no tasks in '{cfg.todo_status}'"
        return "stop"
    sync_dev_checkout(cfg, log)    # before the ticket is claimed: a stale checkout is not the ticket's fault
    candidate = todo[0]["key"]
    ctx["issue_key"] = candidate   # known from here on, so any later failure can be recorded on the ticket
    ctx["title"] = todo[0]["summary"]

    if dry:
        mode = ("DRY RUN: you must NOT change anything on GitHub (no transition_issue, no add_comment; those tools are "
                "not available). Ignore the .venv/ and dist/ folders when reading code.")
        unclear = "do NOT comment on the issue (dry run)"
        ready = "do NOT move it (dry run)"
        tools = ["mcp__github__list_todo", "mcp__github__get_issue"]
    else:
        mode = "Ignore the .venv/ and dist/ folders when reading code."
        unclear = "do NOT comment on the issue and do NOT change its status (the pipeline records the failure itself)"
        ready = "move the issue to 'In Progress' with `transition_issue`"
        tools = ["mcp__github__list_todo", "mcp__github__get_issue", "mcp__github__transition_issue"]
    extra = {}
    if cfg.app.uses_rag:
        try:
            issue = github_client().get_issue(candidate)
        except GitHubError as e:
            raise StageFailure(f"cannot read {candidate}: {e}")
        extra["code_context"] = code_context(cfg, issue, run_dir, log)
    prompt = render(cfg, "intake", todo_status=cfg.todo_status, candidate=candidate, mode_note=mode,
                    unclear_action=unclear, ready_action=ready,
                    protected=", ".join(f"`{p}`" for p in cfg.app.protected), **extra)
    servers = ["github"]
    if cfg.app.uses_rag:
        tools += ["mcp__rag__search_code", "mcp__rag__read_source"]
        servers.append("rag")
    else:
        # Read-only web access, limited to the feed's own domain, so the agent can look at the real feed content
        # instead of guessing (fetched pages are untrusted data; the prompt says so).
        tools.append(f"WebFetch(domain:{cfg.feed_domain})")
    res = run_claude(cfg, "intake", prompt, cwd=cfg.app_repo, schema=INTAKE_SCHEMA,
                     allowed_tools=tools + ["Read", "Glob", "Grep"], run_dir=run_dir, mcp_servers=servers)
    ctx["_cost"] = res["cost_usd"]
    out = res["output"]
    if out["outcome"] == "no_tasks" or out["issue_key"] != candidate:
        raise StageFailure(f"the agent took {out['issue_key']!r} ({out['outcome']}) but the oldest {cfg.todo_status} ticket is {candidate}")
    ctx["title"] = out["title"]
    if out["outcome"] == "unclear":
        raise StageFailure(f"{candidate} cannot be implemented: {out['reason']}")
    protected = f"it needs changes to protected files ({', '.join(cfg.app.protected)}), which only a person may make"
    failed = [protected if check == "allowed_files" else why
              for check, why in INTAKE_CHECKS.items() if out["checks"].get(check) is not True]
    understanding = out["understanding"].strip()
    if failed or not understanding:
        why = "; ".join(failed) or "the agent could not restate the task"
        raise StageFailure(f"{candidate} cannot be implemented: {why}. {out['reason']}")
    ctx["understanding"] = understanding
    if len(out["instructions_md"].strip()) < 100:
        raise StageFailure("intake returned empty/too short instructions")
    (run_dir / "instructions.md").write_text(out["instructions_md"], encoding="utf-8")
    ctx["assumptions"] = [a.strip() for a in out.get("assumptions", []) if a.strip()]
    log(f"task {out['issue_key']}: {out['title']}")
    log(f"understood as: {understanding}")
    if ctx["assumptions"]:
        log(f"assumptions (no questions asked): {'; '.join(ctx['assumptions'])}")
    if not dry:  # verify the agent really moved it, then take ownership of the ticket
        gh = github_client()
        status = gh.get_issue(candidate)["status"]
        if status != "In Progress":
            raise StageFailure(f"{candidate} should be 'In Progress' but is '{status}'")
        ctx["ticket_in_progress"] = True
        try:
            gh.assign(candidate, cfg.assignee)
        except GitHubError as e:
            raise StageFailure(f"could not assign {candidate} to {cfg.assignee}: {e}")
        log(f"{candidate} is In Progress and assigned to {cfg.assignee}")
        assumed = "".join(f"\n- {a}" for a in ctx["assumptions"]) or " none"
        try:
            gh.add_comment(candidate, f"Automated pipeline: I understood the task and can implement it.\n\n"
                                      f"{understanding}\n\nAssumptions:{assumed}")
        except GitHubError as e:
            raise StageFailure(f"could not comment on {candidate}: {e}")


# ---------------------------------------------------------------- 2. implement
IMPLEMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "outcome": {"type": "string", "enum": ["done", "failed"]},
        "summary": {"type": "string"}, "version": {"type": "string"}, "package": {"type": "string"},
        "test_files": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["outcome", "summary", "version", "package", "test_files"],
}


def _clone_url(cfg: Config) -> str:
    p = sh(["git", "remote", "get-url", "origin"], cfg.app_repo, check=False)
    return p.stdout.strip() or str(cfg.app_repo)


def deploy_baseline(cfg: Config, work: Path, log) -> None:
    """Deploy the untouched clone of main, so the "old app" that stage 3 tests (and that a rollback returns to) is
    main, not whatever the last run left running (a rejected or later amended pull request)."""
    if cfg.app.name == "mynews":
        sh([cfg.python, "scripts/package.py"], work)
        built = work / "dist" / f"mynews-{cfg.app.version(work)}.zip"
    else:
        built = cfg.app.build_package(work)
    version = cfg.app.version(work)
    cfg.package_dir.mkdir(parents=True, exist_ok=True)
    package = cfg.package_dir / built.name
    shutil.copy2(built, package)
    res = deployer_call(cfg, "apply_patch", {"package_path": package.as_posix(), **cfg.app.baseline_args})
    if not res.get("ok"):
        raise StageFailure(f"could not deploy main (v{version}) as the baseline: {res.get('error', res)}")
    log(f"baseline: deployed main (v{version}) before making the change")


def implement(ctx, cfg, run_dir, log):
    work = run_dir / "work" / cfg.app.name
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.parent.mkdir(parents=True, exist_ok=True)
    sh(["git", "clone", "-q", _clone_url(cfg), str(work)], run_dir)
    for key in ("user.name", "user.email"):
        sh(["git", "config", key, git(cfg.app_repo, "config", key)], work)
    branch = f"task/{ctx['issue_key']}"
    if git(work, "ls-remote", "--heads", "origin", branch):   # left over from an earlier attempt
        branch += f"-{ctx['run_id']}"
    git(work, "checkout", "-q", "-b", branch)
    ctx.update(work_dir=str(work), branch=branch,
               base_version=cfg.app.version(work), base_head=git(work, "rev-parse", "HEAD"))
    deploy_baseline(cfg, work, log)

    py = Path(cfg.python).as_posix()
    prompt = render(cfg, "implement", branch=branch, python=py, instructions=instructions_text(ctx, run_dir))
    tools = ["Read", "Edit", "Write", "Glob", "Grep", f"Bash({py}:*)", "Bash(git status:*)", "Bash(git diff:*)"]
    res = run_claude(cfg, "implement", prompt, cwd=work, schema=IMPLEMENT_SCHEMA, allowed_tools=tools,
                     run_dir=run_dir, permission_mode="acceptEdits")
    ctx["_cost"] = res["cost_usd"]
    out = res["output"]
    if res["permission_denials"]:
        log(f"warning: {len(res['permission_denials'])} permission denial(s), see implement/result.json")
    if out["outcome"] != "done":
        raise StageFailure(f"agent could not implement the task: {out['summary']}")

    # --- independent verification of what the agent claims
    version = cfg.app.version(work)
    if version != out["version"] or version == ctx["base_version"]:
        raise StageFailure(f"the version must be bumped (base {ctx['base_version']}, file {version}, reported {out['version']})")
    if git(work, "rev-parse", "HEAD") != ctx["base_head"]:
        raise StageFailure("agent committed or moved HEAD; only the orchestrator may commit")
    touched = git(work, "diff", "--name-only", "--no-renames", "HEAD").splitlines() \
        + git(work, "ls-files", "--others", "--exclude-standard").splitlines()
    forbidden = [f for f in touched if f.startswith(cfg.app.protected)]
    if forbidden:
        raise StageFailure(f"the agent changed protected files (CI and helper scripts): {forbidden}")
    command, extra_env = cfg.app.offline_test(cfg.python, work)
    offline = sh(command, work, check=False, env=extra_env)
    (run_dir / "test_offline.txt").write_text((offline.stdout or "") + (offline.stderr or ""), encoding="utf-8")
    if offline.returncode != 0:
        raise StageFailure("the local test run failed; see test_offline.txt")
    # the test files are what git says changed under tests/, not what the agent lists
    tests = sorted({t for t in touched if t.startswith("tests/") and t.endswith(".py") and (work / t).is_file()})
    if not tests:
        raise StageFailure("no test file was added or changed under tests/")
    ctx["new_tests"] = new_test_ids(cfg, work, ctx["base_head"], run_dir)
    if not ctx["new_tests"]:
        raise StageFailure("the agent added no new test: changing existing tests does not prove the change")
    if cfg.app.name == "mynews":
        pkg = work / out["package"]
        if not pkg.is_file() or pkg.name != f"mynews-{version}.zip":
            raise StageFailure(f"package missing or wrong name: {pkg}")
        with zipfile.ZipFile(pkg) as z:
            if z.read("VERSION").decode().strip() != version:
                raise StageFailure("VERSION inside the package does not match")
    else:
        try:
            pkg = cfg.app.build_package(work)
        except ValueError as e:
            raise StageFailure(str(e))
    changed = git(work, "status", "--porcelain")
    if not changed:
        raise StageFailure("no changes in the working tree")
    (run_dir / "git-status.txt").write_text(changed, encoding="utf-8")

    cfg.package_dir.mkdir(parents=True, exist_ok=True)
    target = cfg.package_dir / pkg.name
    shutil.copy2(pkg, target)
    ctx.update(version=version, package_path=target.as_posix(), test_files=tests, summary=out["summary"])
    log(f"implemented v{version}, tests: {tests}, package: {target.name}")


# ---------------------------------------------------------------- 3. test before
def test_before(ctx, cfg, run_dir, log):
    if app_version(cfg) is None:
        raise StageFailure(f"{cfg.app.name} is not answering at {cfg.app_url}; deploy a baseline first")
    r = run_tests(cfg, ctx, run_dir, "test_before")
    ctx["tests_before"] = r
    log(f"tests before: exit {r['exit_code']}, {r['failed']} failed, {r['passed']} passed")
    if r["exit_code"] == 0:
        raise StageFailure("tests PASS on the old app: they do not prove the change (expected failures)")
    if r["exit_code"] != 1:
        raise StageFailure(f"pytest exit code {r['exit_code']} (error, not a test failure); see test_before.txt")
    passing = [t for t in ctx["new_tests"] if t not in r["failed_tests"]]
    if passing:
        raise StageFailure(f"{len(passing)} new test(s) PASS on the old app, so they do not prove the change: "
                           f"{', '.join(passing[:5])}")
    outside = [f for f in r["failed_files"] if f not in ctx["test_files"]]
    if outside:
        raise StageFailure(f"existing tests fail on the old app ({outside}); the baseline is not clean")


# ---------------------------------------------------------------- 4. deploy
DEPLOY_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}, "old_version": {"type": ["string", "null"]},
                   "new_version": {"type": ["string", "null"]}, "message": {"type": "string"}},
    "required": ["ok", "old_version", "new_version", "message"],
}


def deploy(ctx, cfg, run_dir, log):
    deployer_call(cfg, "get_status")  # preflight: deployer up and token valid
    ctx["version_before_deploy"] = app_version(cfg)
    prompt = render(cfg, "deploy", package=ctx["package_path"])
    res = run_claude(cfg, "deploy", prompt, cwd=run_dir, schema=DEPLOY_SCHEMA,
                     allowed_tools=["mcp__deployer__get_status", "mcp__deployer__apply_patch"],
                     run_dir=run_dir, mcp_servers=["deployer"])
    ctx["_cost"] = res["cost_usd"]
    out = res["output"]
    if not out["ok"]:
        raise StageFailure(f"apply_patch failed: {out['message']}")
    ctx["deployed_new_version"] = True
    live = app_version(cfg)
    if live != ctx["version"]:
        raise StageFailure(f"agent reported success but the app serves version {live}, expected {ctx['version']}")
    log(f"deployed: app now serves v{live} (was {ctx['version_before_deploy']})")


# ---------------------------------------------------------------- 5. test after
def test_after(ctx, cfg, run_dir, log):
    r = run_tests(cfg, ctx, run_dir, "test_after")
    ctx["tests_after"] = r
    log(f"tests after: exit {r['exit_code']}, {r['failed']} failed, {r['passed']} passed")
    if r["exit_code"] != 0:
        raise StageFailure(f"tests still fail after deploy: {r['failed_tests'] or 'see test_after.txt'}")


# ---------------------------------------------------------------- 6. commit
def commit(ctx, cfg, run_dir, log):
    work = Path(ctx["work_dir"])
    git(work, "add", "-A")
    if not git(work, "diff", "--cached", "--name-only"):
        raise StageFailure("nothing to commit")
    subject = f"{ctx['issue_key']}: {ctx['title']}"
    if len(subject) > 72:
        subject = subject[:71].rstrip() + "…"
    msg = (f"{subject}\n\n{ctx['summary']}\n\n"
           f"Version: {ctx['version']}\nTicket: {ctx['issue_key']}\nPipeline run: {ctx['run_id']}\n\n{COAUTHOR}\n")
    git(work, "commit", "-q", "-m", msg)
    ctx["commit"] = git(work, "rev-parse", "--short", "HEAD")
    log(f"committed {ctx['commit']} on {ctx['branch']}")
    if ctx["dry_run"] or ctx["no_push"]:
        log("push and pull request skipped (dry-run / --no-push)")
        return
    git(work, "push", "-q", "origin", ctx["branch"])
    ctx["pushed"] = True
    log(f"pushed {ctx['branch']} to origin")
    body = (f"{ctx['summary']}\n\n{assumptions_text(ctx)}Version: {ctx['version']}\n{test_results(ctx)}\n"
            f"Pipeline run: {ctx['run_id']}\n\nCloses #{ctx['issue_key'].split('-')[1]}")
    try:
        ctx["pr_url"] = github_client().open_pull_request(ctx["branch"], subject, body)
    except GitHubError as e:
        raise StageFailure(f"the branch is pushed but the pull request could not be opened: {e}")
    log(f"pull request opened: {ctx['pr_url']}")


def assumptions_text(ctx: dict) -> str:
    assumed = ctx.get("assumptions") or []
    if not assumed:
        return ""
    return ("Assumptions made (the ticket was ambiguous, no questions were asked):\n"
            + "\n".join(f"- {a}" for a in assumed) + "\n\n")


def test_results(ctx: dict) -> str:
    tb, ta = ctx["tests_before"], ctx["tests_after"]
    return (f"Tests before deploy: {tb['failed']} failed as expected. After deploy: {ta['passed']} passed, "
            f"{ta['failed']} failed.")


# ---------------------------------------------------------------- 7. close
CLOSE_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}, "final_status": {"type": "string"}, "message": {"type": "string"}},
    "required": ["ok", "final_status", "message"],
}


def close(ctx, cfg, run_dir, log):
    if ctx["dry_run"]:
        log("dry run: GitHub ticket not touched")
        return
    if not ctx.get("pr_url"):
        log("no pull request (--no-push): GitHub ticket not touched")
        return
    comment = (f"Implemented by the automated pipeline and waiting for review: {ctx['pr_url']}\n\n{ctx['summary']}\n\n"
               f"{assumptions_text(ctx)}Version: {ctx['version']} (already running locally, not yet merged)\n"
               f"{test_results(ctx)}\nRun: {ctx['run_id']}")
    prompt = render(cfg, "close", issue_key=ctx["issue_key"], comment=comment)
    res = run_claude(cfg, "close", prompt, cwd=run_dir, schema=CLOSE_SCHEMA,
                     allowed_tools=["mcp__github__add_comment", "mcp__github__transition_issue", "mcp__github__get_issue"],
                     run_dir=run_dir, mcp_servers=["github"])
    ctx["_cost"] = res["cost_usd"]
    status = github_client().get_issue(ctx["issue_key"])["status"]
    if status != cfg.review_status:
        raise StageFailure(f"{ctx['issue_key']} should be '{cfg.review_status}' but is '{status}'")
    log(f"{ctx['issue_key']} is In Review")


def check_pushed(cfg: Config) -> None:
    """Stage 2 clones from origin, so commits that exist only in the dev checkout would be missing from the run."""
    # Compares with the last known origin/main (a push updates it): no network needed.
    p = sh(["git", "rev-list", "--count", "origin/main..main"], cfg.app_repo, check=False)
    ahead = p.stdout.strip()
    if p.returncode == 0 and ahead != "0":   # no origin: the clone is made from the checkout itself
        raise StageFailure(f"{cfg.app_repo} has {ahead} commit(s) on main that are not on GitHub, and the pipeline "
                           f"clones from GitHub; run `git push` there, then run again. The ticket was not touched.")


def preflight(cfg: Config, first: int, last: int, dry_run: bool = False) -> None:
    """Fail fast, before any ticket change or agent work, if something the selected stages need is missing."""
    stages = range(first, last + 1)
    if 1 in stages or 2 in stages:
        check_pushed(cfg)
    if cfg.app.uses_rag and 1 in stages:
        rag_search(cfg, "preflight", 1)   # before any ticket change
    needs_deployer = (3, 4, 5) if cfg.app.name == "mynews" else (2, 3, 4, 5)
    if any(n in stages for n in needs_deployer):
        deployer_call(cfg, "get_status")  # raises StageFailure if unreachable or token rejected
    if any(n in stages for n in (3, 4, 5)) and (2 not in stages or cfg.app.name == "mynews"):
        if app_version(cfg) is None:
            raise StageFailure(f"{cfg.app.name} is not answering at {cfg.app_url}; deploy a baseline first")
    if any(n in stages for n in (1, 2, 4, 7)):
        check_login(cfg)
    if first <= 1 <= last and not dry_run:
        # Failure handling needs the broken status and an assignable owner; without them a failed
        # ticket could not be parked and the next run would pick it up again.
        try:
            gh = github_client()
            have = gh.project_statuses()
            missing = [n for n in (cfg.todo_status, "In Progress", cfg.review_status, cfg.broken_status) if n not in have]
            if missing:
                raise StageFailure(f"the GitHub project has no status {missing} (it has {sorted(have)})")
            if not gh.can_assign(cfg.assignee):
                raise StageFailure(f"{cfg.assignee} cannot be assigned; add it as a collaborator of the repository")
        except GitHubError as e:
            raise StageFailure(f"GitHub preflight failed: {e}")


STAGES = [
    (1, "intake", intake), (2, "implement", implement), (3, "test_before", test_before),
    (4, "deploy", deploy), (5, "test_after", test_after), (6, "commit", commit), (7, "close", close),
]


# ---------------------------------------------------------------- failure handling
def cleanup_after_failure(ctx: dict, cfg: Config, stage_no: int, reason: str, log) -> None:
    """Undo what can be undone: roll the app back if the new version is live and tests failed; then record the
    failure on the ticket (comment, owner, broken status). Never raises."""
    try:
        if ctx.get("deployed_new_version") and stage_no == 5:
            r = deployer_call(cfg, "rollback")
            log(f"rollback: {r}")
            ctx["rolled_back"] = bool(r.get("ok"))
    except Exception as e:  # noqa: BLE001
        log(f"rollback failed: {e}")
    key = ctx.get("issue_key")
    if not key:
        return
    if ctx.get("dry_run"):
        log(f"dry run: {key} left untouched on GitHub")
        return
    stage_name = {n: name for n, name, _ in STAGES}.get(stage_no, str(stage_no))
    try:
        gh = github_client()
    except GitHubError as e:
        log(f"cannot update GitHub: {e}")
        return
    note = " The app was rolled back to the previous version." if ctx.get("rolled_back") else ""
    if ctx.get("pr_url"):
        note += f" The pull request is still open: {ctx['pr_url']}"
    try:
        gh.add_comment(key, f"Automated pipeline: this task could not be completed (stage {stage_no}, {stage_name}).\n\n"
                      f"{reason[:1500]}\n\n{note.strip()}\nThe ticket was moved to '{cfg.broken_status}'. "
                      f"Run: {ctx['run_id']}")
    except Exception as e:  # noqa: BLE001
        log(f"could not comment on {key}: {e}")
    try:
        gh.assign(key, cfg.assignee)
    except Exception as e:  # noqa: BLE001
        log(f"could not assign {key}: {e}")
    try:
        gh.transition(key, cfg.broken_status)
        ctx["ticket_broken"] = True
        log(f"{key}: commented and moved to {cfg.broken_status}")
    except Exception as e:  # noqa: BLE001
        log(f"could not move {key} to {cfg.broken_status}: {e}")
        try:  # never leave it in the to-do status: the next run would pick the same ticket up again
            if gh.get_issue(key)["status"] == cfg.todo_status:
                gh.transition(key, "In Progress")
                log(f"{key} parked in In Progress instead")
        except Exception as e2:  # noqa: BLE001
            log(f"could not park {key}: {e2}")
