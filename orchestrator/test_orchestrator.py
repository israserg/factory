"""Offline tests: the claude CLI is replaced by fake_claude.py, no network, no GitHub, no deployer."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import claude_stage
import run_pipeline
import stages
from claude_stage import StageFailure, run_claude, write_mcp_config
from config import Config

HERE = Path(__file__).parent
SCHEMA = {"type": "object", "properties": {"outcome": {"type": "string"}}, "required": ["outcome"]}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "call.json"))
    c = Config(state_dir=tmp_path / "state", deployer_token="s3cret", history_file=tmp_path / "history.jsonl")
    c.claude_cmd = [sys.executable, str(HERE / "fake_claude.py")]
    return c


def test_run_claude_parses_structured_output_and_builds_safe_command(cfg, tmp_path):
    res = run_claude(cfg, "intake", "hello prompt", cwd=tmp_path, schema=SCHEMA,
                     allowed_tools=["Read", "mcp__github__get_issue"], run_dir=tmp_path / "run",
                     mcp_servers=["github"])
    assert res["output"]["issue_key"] == "GH-9" and res["cost_usd"] == 0.0123 and res["turns"] == 3
    call = json.loads((tmp_path / "call.json").read_text())
    argv = call["argv"]
    assert call["prompt"] == "hello prompt"                       # prompt goes via stdin, not argv
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert argv[argv.index("--setting-sources") + 1] == "project"  # user plugins kept out
    assert argv[argv.index("--allowedTools") + 1] == "Read,mcp__github__get_issue"
    assert "--max-budget-usd" in argv and "--max-turns" in argv
    assert (tmp_path / "run" / "intake" / "prompt.md").read_text() == "hello prompt"
    assert (tmp_path / "run" / "intake" / "result.json").exists()


def test_disallowed_tools_are_passed_to_the_cli_only_when_given(cfg, tmp_path):
    run_claude(cfg, "intake", "p", cwd=tmp_path, schema=SCHEMA, allowed_tools=["Read"], run_dir=tmp_path / "a",
               disallowed_tools=["WebSearch"])
    argv = json.loads((tmp_path / "call.json").read_text())["argv"]
    assert argv[argv.index("--disallowedTools") + 1] == "WebSearch"
    run_claude(cfg, "intake", "p", cwd=tmp_path, schema=SCHEMA, allowed_tools=["Read"], run_dir=tmp_path / "b")
    assert "--disallowedTools" not in json.loads((tmp_path / "call.json").read_text())["argv"]


def test_both_prompts_forbid_tests_that_pass_vacuously(cfg):
    intake = stages.render(cfg, "intake", todo_status="Backlog", candidate="GH-1", mode_note="m", unclear_action="u",
                           ready_action="r", protected="x")
    impl = stages.render(cfg, "implement", branch="b", python="p", instructions="i")
    for prompt in (intake, impl):
        assert "never pass vacuously" in prompt and "assert any(...)" in prompt
        assert "if x is None: continue" in prompt
    assert "plan the fix at the data source" in intake          # intake: look at where the data really lives
    assert "return outcome `failed`" in impl                    # implement: no passing-by-default test


def test_implement_prompt_spells_out_which_tool_to_use_for_what(cfg):
    p = stages.render(cfg, "implement", branch="b", python="/opt/py/python", instructions="i")
    assert "ONLY with the Write and Edit tools" in p and "chaining" in p
    assert "`/opt/py/python scripts/test_local.py`" in p and "no `cd`" in p


@pytest.mark.parametrize("mode,fragment", [("garbage", "unparsable"), ("error", "agent failed"),
                                           ("no_structured", "agent failed")])
def test_run_claude_failures_become_stage_failures(cfg, tmp_path, monkeypatch, mode, fragment):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    with pytest.raises(StageFailure, match=fragment):
        run_claude(cfg, "intake", "p", cwd=tmp_path, schema=SCHEMA, allowed_tools=["Read"], run_dir=tmp_path / "r")


def test_mcp_config_has_both_servers_and_forward_slashes(cfg, tmp_path):
    p = write_mcp_config(tmp_path / "m.json", cfg, ["github", "deployer"])
    conf = json.loads(p.read_text())["mcpServers"]
    assert conf["github"]["type"] == "stdio" and "\\" not in conf["github"]["command"]
    assert conf["deployer"]["headers"]["Authorization"] == "Bearer s3cret"


def test_parse_pytest_extracts_failures():
    out = ("FAILED tests/test_stats.py::test_count - assert 404 == 200\n"
           "FAILED tests/test_stats.py::test_other - boom\n2 failed, 4 passed in 0.5s\n")
    r = stages.parse_pytest(out, 1)
    assert r["failed"] == 2 and r["passed"] == 4
    assert r["failed_files"] == ["tests/test_stats.py"]
    assert r["failed_tests"][0] == "tests/test_stats.py::test_count"


def test_render_fills_and_rejects_leftovers(cfg, tmp_path):
    cfg.prompts_dir = tmp_path
    (tmp_path / "t.md").write_text("hi {{name}} {{other}}")
    assert stages.render(cfg, "t", name="x", other="y") == "hi x y"
    with pytest.raises(RuntimeError, match="unfilled"):
        stages.render(cfg, "t", name="x")


def test_real_prompts_have_all_placeholders_filled(cfg):
    stages.render(cfg, "intake", todo_status="Backlog", candidate="GH-1", mode_note="m", unclear_action="u",
                  ready_action="r", protected="x")
    stages.render(cfg, "implement", branch="b", python="p", instructions="i")
    stages.render(cfg, "deploy", package="x.zip")
    stages.render(cfg, "close", issue_key="GH-1", comment="c")


def _run(monkeypatch, cfg, fake_stages, argv, preflight=lambda *a: None):
    monkeypatch.setattr(run_pipeline, "preflight", preflight)
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(run_pipeline, "STAGES", fake_stages)
    monkeypatch.setattr(sys, "argv", ["run_pipeline.py", *argv])
    return run_pipeline.main()


def test_pipeline_stops_gracefully_when_a_stage_says_stop(cfg, monkeypatch):
    def intake(ctx, cfg, run_dir, log):
        ctx["stop_reason"] = "no tasks in 'Backlog'"
        return "stop"

    def never(ctx, cfg, run_dir, log):
        raise AssertionError("must not run after stop")

    rc = _run(monkeypatch, cfg, [(1, "intake", intake), (2, "implement", never)], ["--dry-run"])
    assert rc == 0
    run = next(cfg.state_dir.iterdir())
    ctx = json.loads((run / "run.json").read_text())
    assert ctx["status"] == "stopped" and "implement" not in ctx["stages"]


def test_pipeline_failure_runs_cleanup_and_returns_1(cfg, monkeypatch):
    cleaned = []

    def boom(ctx, cfg, run_dir, log):
        raise StageFailure("tests still fail")

    monkeypatch.setattr(run_pipeline, "cleanup_after_failure",
                        lambda ctx, cfg, no, reason, log: cleaned.append((no, reason)))
    rc = _run(monkeypatch, cfg, [(1, "intake", lambda *a: None), (2, "implement", boom)], [])
    assert rc == 1 and cleaned == [(2, "tests still fail")]
    ctx = json.loads((next(cfg.state_dir.iterdir()) / "run.json").read_text())
    assert ctx["status"] == "failed" and ctx["stages"]["intake"]["status"] == "ok"


def test_unexpected_crash_is_handled_like_a_stage_failure(cfg, monkeypatch):
    cleaned = []

    def bug(ctx, cfg, run_dir, log):
        raise RuntimeError("oops")

    monkeypatch.setattr(run_pipeline, "cleanup_after_failure",
                        lambda ctx, cfg, no, reason, log: cleaned.append((no, reason)))
    assert _run(monkeypatch, cfg, [(2, "implement", bug)], []) == 1
    assert cleaned == [(2, "unexpected pipeline error: RuntimeError: oops")]

class FakeGitHub:
    def __init__(self, todo=("GH-9",), statuses=("Backlog", "In Progress", "In Review", "Broken Issue"),
                 status="In Progress", fail_transition_to=()):
        self.todo, self.statuses, self.status = list(todo), set(statuses), status
        self.fail_transition_to = set(fail_transition_to)
        self.calls = []
        self.assignable = True
        self.in_review = []

    def open_pull_request(self, head, title, body, base="main"):
        self.calls.append(("pr", head, title, body))
        return "https://github.com/israserg/mynews/pull/1"

    def list_issues(self, status="Backlog", limit=20):
        if status == "In Review":
            return [{"key": k, "summary": "s", "status": status, "created": ""} for k in self.in_review]
        return [{"key": k, "summary": "s", "status": status, "created": ""} for k in self.todo]

    def get_issue(self, key):
        return {"key": key, "status": self.status}

    def project_statuses(self):
        return self.statuses

    def can_assign(self, login):
        return self.assignable

    def assign(self, key, login):
        self.calls.append(("assign", key, login))

    def add_comment(self, key, text):
        self.calls.append(("comment", key, text))

    def transition(self, key, to_status):
        if to_status in self.fail_transition_to:
            raise stages.GitHubError(f"no status {to_status}")
        self.calls.append(("transition", key, to_status))
        self.status = to_status


@pytest.fixture
def board(monkeypatch):
    fake = FakeGitHub()
    monkeypatch.setattr(stages, "github_client", lambda: fake)
    monkeypatch.setattr(stages, "sync_dev_checkout", lambda cfg, log: None)   # the tests' folder is no git repo
    return fake


def test_dev_checkout_not_on_main_stops_the_run_before_the_ticket_is_claimed(cfg, tmp_path):
    subprocess.run(["git", "init", "-q", "-b", "feature"], cwd=tmp_path, check=True)
    cfg.mynews_repo = tmp_path
    with pytest.raises(StageFailure, match="clean checkout of main"):
        stages.sync_dev_checkout(cfg, lambda m: None)


def _intake_env(cfg, tmp_path, monkeypatch, mode):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    cfg.mynews_repo = tmp_path
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    return run_dir, []


def test_ambiguous_ticket_is_not_a_reason_to_stop_assumptions_are_recorded(cfg, tmp_path, monkeypatch, board):
    run_dir, logged = _intake_env(cfg, tmp_path, monkeypatch, "intake_ambiguous")
    ctx = {"dry_run": True, "run_id": "t"}
    assert stages.intake(ctx, cfg, run_dir, logged.append) is None       # None = continue, not "stop"
    assert ctx["assumptions"] == ["'nicer' interpreted as a larger header title"]   # blanks dropped
    assert "Assumptions" in (run_dir / "instructions.md").read_text()
    assert any("no questions asked" in m for m in logged)
    assert board.calls == []                                               # dry run: no ticket writes at all


def test_ready_is_refused_when_a_readiness_check_is_false(cfg, tmp_path, monkeypatch, board):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "intake_vague")
    ctx = {"dry_run": False}
    with pytest.raises(stages.StageFailure, match="does not say what the result should be"):
        stages.intake(ctx, cfg, tmp_path, lambda m: None)
    assert not (tmp_path / "instructions.md").exists()


def test_intake_takes_ownership_when_it_claims_the_ticket(cfg, tmp_path, monkeypatch, board):
    run_dir, logged = _intake_env(cfg, tmp_path, monkeypatch, "intake_ambiguous")
    ctx = {"dry_run": False, "run_id": "t"}
    stages.intake(ctx, cfg, run_dir, logged.append)
    assert ("assign", "GH-9", "israserg-bot") in board.calls
    assert ctx["ticket_in_progress"] and any("assigned to israserg-bot" in m for m in logged)


def test_intake_with_empty_todo_stops_without_calling_the_agent(cfg, tmp_path, monkeypatch, board):
    run_dir, logged = _intake_env(cfg, tmp_path, monkeypatch, "ok")
    board.todo = []
    ctx = {"dry_run": False, "run_id": "t"}
    assert stages.intake(ctx, cfg, run_dir, logged.append) == "stop"
    assert ctx["stop_reason"] == "no tasks in 'Backlog'" and not (tmp_path / "call.json").exists()


def test_task_that_cannot_be_implemented_is_a_failure_not_a_quiet_stop(cfg, tmp_path, monkeypatch, board):
    run_dir, logged = _intake_env(cfg, tmp_path, monkeypatch, "intake_unclear")
    ctx = {"dry_run": False, "run_id": "t"}
    with pytest.raises(StageFailure, match="GH-9 cannot be implemented: needs credentials"):
        stages.intake(ctx, cfg, run_dir, logged.append)
    assert ctx["issue_key"] == "GH-9"          # recorded, so cleanup can park the ticket
    argv = json.loads((tmp_path / "call.json").read_text())["argv"]
    assert "mcp__github__add_comment" not in argv[argv.index("--allowedTools") + 1]   # the agent may not comment


@pytest.mark.parametrize("dry", [True, False])
def test_intake_may_read_the_feed_domain_only(cfg, tmp_path, monkeypatch, board, dry):
    run_dir, logged = _intake_env(cfg, tmp_path, monkeypatch, "intake_ambiguous")
    stages.intake({"dry_run": dry, "run_id": "t"}, cfg, run_dir, logged.append)
    argv = json.loads((tmp_path / "call.json").read_text())["argv"]
    tools = argv[argv.index("--allowedTools") + 1].split(",")
    assert "WebFetch(domain:tldr.tech)" in tools        # the feed's own domain
    assert "WebFetch" not in tools                       # never the whole internet
    assert ("mcp__github__transition_issue" in tools) is (not dry)   # dry run still has no ticket write tools


def test_intake_prompt_treats_fetched_web_content_as_untrusted_data(cfg):
    p = stages.render(cfg, "intake", todo_status="Backlog", candidate="GH-1", mode_note="m", unclear_action="u",
                      ready_action="r", protected="x")
    assert "WebFetch" in p and "only the tldr.tech domain" in p and "untrusted DATA" in p


def test_agent_taking_a_different_ticket_is_rejected(cfg, tmp_path, monkeypatch, board):
    run_dir, logged = _intake_env(cfg, tmp_path, monkeypatch, "intake_other")
    with pytest.raises(StageFailure, match="oldest Backlog ticket is GH-9"):
        stages.intake({"dry_run": False, "run_id": "t"}, cfg, run_dir, logged.append)


def test_failure_is_recorded_on_the_ticket_comment_owner_then_broken_status(cfg, board):
    ctx = {"dry_run": False, "run_id": "r1", "issue_key": "GH-9"}
    logged = []
    stages.cleanup_after_failure(ctx, cfg, 2, "agent could not implement the task: needs a database", logged.append)
    kinds = [c[0] for c in board.calls]
    assert kinds == ["comment", "assign", "transition"]                    # in this order
    comment = next(c for c in board.calls if c[0] == "comment")
    assert "stage 2, implement" in comment[2] and "needs a database" in comment[2] and "r1" in comment[2]
    assert ("assign", "GH-9", "israserg-bot") in board.calls
    assert ("transition", "GH-9", "Broken Issue") in board.calls
    assert ctx["ticket_broken"] and any("moved to Broken Issue" in m for m in logged)


def test_failure_after_deploy_rolls_back_and_says_so(cfg, board, monkeypatch):
    monkeypatch.setattr(stages, "deployer_call", lambda c, tool, args=None: {"ok": True})
    ctx = {"dry_run": False, "run_id": "r1", "issue_key": "GH-9", "deployed_new_version": True}
    stages.cleanup_after_failure(ctx, cfg, 5, "tests still fail", print)
    assert ctx["rolled_back"] is True
    assert "rolled back" in next(c for c in board.calls if c[0] == "comment")[2]


def test_dry_run_failure_never_touches_the_ticket(cfg, board):
    logged = []
    stages.cleanup_after_failure({"dry_run": True, "run_id": "r", "issue_key": "GH-9"}, cfg, 2, "x", logged.append)
    assert board.calls == [] and any("left untouched" in m for m in logged)


def test_failure_before_a_ticket_was_picked_changes_nothing(cfg, board):
    stages.cleanup_after_failure({"dry_run": False, "run_id": "r"}, cfg, 1, "GitHub down", print)
    assert board.calls == []


def test_ticket_is_never_left_in_todo_if_broken_status_is_unavailable(cfg, monkeypatch):
    fake = FakeGitHub(status="Backlog", fail_transition_to={"Broken Issue"})
    monkeypatch.setattr(stages, "github_client", lambda: fake)
    logged = []
    stages.cleanup_after_failure({"dry_run": False, "run_id": "r", "issue_key": "GH-9"}, cfg, 3, "x", logged.append)
    assert ("transition", "GH-9", "In Progress") in fake.calls            # parked so the next run skips it
    assert any("could not move GH-9" in m for m in logged)


def test_prompts_tell_agents_never_to_ask_questions(cfg):
    intake = stages.render(cfg, "intake", todo_status="Backlog", candidate="GH-1", mode_note="m", unclear_action="u",
                           ready_action="r", protected="x")
    impl = stages.render(cfg, "implement", branch="b", python="p", instructions="i")
    assert "NEVER stop to ask questions" in intake and "assumptions" in intake
    assert "Never stop to ask questions" in impl


def test_preflight_failure_stops_before_any_stage(cfg, monkeypatch, capsys):
    def down(*a):
        raise StageFailure("deployer unreachable")

    def never(ctx, cfg, run_dir, log):
        raise AssertionError("no stage may run when preflight fails")

    rc = _run(monkeypatch, cfg, [(1, "intake", never)], [], preflight=down)
    assert rc == 1
    out = capsys.readouterr().out
    assert "FAILED preflight: deployer unreachable" in out and "result: failed" in out
    ctx = json.loads((next(cfg.state_dir.iterdir()) / "run.json").read_text())
    assert ctx["status"] == "failed" and ctx["stages"] == {}


def test_preflight_checks_only_what_the_selected_stages_need(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(stages, "deployer_call", lambda c, tool, args=None: calls.append(tool) or {})
    monkeypatch.setattr(stages, "app_version", lambda c: "0.1.0")
    stages.preflight(cfg, 1, 2, dry_run=True)   # intake + implement need neither deployer nor app
    assert calls == []
    stages.preflight(cfg, 1, 7, dry_run=True)
    assert calls == ["get_status"]
    monkeypatch.setattr(stages, "app_version", lambda c: None)
    with pytest.raises(StageFailure, match="not answering"):
        stages.preflight(cfg, 3, 5)


def test_preflight_requires_broken_status_and_assignable_owner(cfg, monkeypatch):
    fake = FakeGitHub(statuses=("Backlog", "In Progress", "In Review"))      # no 'Broken Issue'
    monkeypatch.setattr(stages, "github_client", lambda: fake)
    with pytest.raises(StageFailure, match="has no status .*Broken Issue"):
        stages.preflight(cfg, 1, 2)
    stages.preflight(cfg, 1, 2, dry_run=True)                                # dry run does not need it
    fake.statuses.add("Broken Issue")
    stages.preflight(cfg, 1, 2)                                              # now fine
    fake.assignable = False
    with pytest.raises(StageFailure, match="cannot be assigned"):
        stages.preflight(cfg, 1, 2)


def test_preflight_stops_on_an_expired_claude_login(cfg, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "error")
    with pytest.raises(StageFailure, match="check the login"):
        stages.preflight(cfg, 1, 2, dry_run=True)


def test_claude_never_receives_our_tokens(monkeypatch):
    for name in ("GITHUB_TOKEN", "DEPLOYER_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"):
        monkeypatch.setenv(name, "x")
    env = claude_stage.claude_env()
    assert "GITHUB_TOKEN" not in env and "DEPLOYER_TOKEN" not in env and env["CLAUDE_CODE_OAUTH_TOKEN"] == "x"
    seen = stages.sh([sys.executable, "-c", "import os; print(sorted(os.environ))"], HERE).stdout
    assert "TOKEN" not in seen.replace("MESSAGING_TOKEN", "")   # tests run with no token at all


def test_single_stage_rerun_loads_saved_state(cfg, monkeypatch):
    seen = {}

    def one(ctx, cfg, run_dir, log):
        ctx["issue_key"] = "GH-5"

    def two(ctx, cfg, run_dir, log):
        seen["key"] = ctx.get("issue_key")

    fake = [(1, "intake", one), (2, "implement", two)]
    assert _run(monkeypatch, cfg, fake, ["--only", "1"]) == 0
    run_id = next(cfg.state_dir.iterdir()).name
    assert _run(monkeypatch, cfg, fake, ["--run-id", run_id, "--only", "2"]) == 0
    assert seen["key"] == "GH-5"


def test_placeholders_inside_inserted_values_are_left_alone(cfg):
    text = stages.render(cfg, "implement", branch="b", python="py", instructions="use {{VERSION}} and {{branch}}")
    assert "use {{VERSION}} and {{branch}}" in text


def test_missing_template_value_is_still_an_error(cfg):
    with pytest.raises(RuntimeError, match="unfilled placeholders"):
        stages.render(cfg, "implement", branch="b")


def test_every_run_is_added_to_the_history(cfg, monkeypatch):
    def intake(ctx, cfg, run_dir, log):
        ctx["issue_key"], ctx["title"] = "GH-9", "Make it nicer"
        raise StageFailure("not clear enough")

    monkeypatch.setattr(run_pipeline, "cleanup_after_failure", lambda *a: None)
    _run(monkeypatch, cfg, [(1, "intake", intake)], [])

    def bad_preflight(*a):
        raise StageFailure("deployer unreachable")

    _run(monkeypatch, cfg, [], ["--dry-run", "--run-id", "second"], preflight=bad_preflight)
    first, second = [json.loads(l) for l in cfg.history_file.read_text().splitlines()]
    assert (first["ticket"], first["status"], first["failed_stage"]) == ("GH-9", "failed", "intake")
    assert first["message"] == "not clear enough" and first["dry_run"] is False
    assert (second["failed_stage"], second["dry_run"], second["ticket"]) == ("preflight", True, None)


def test_no_new_ticket_while_one_waits_for_review(cfg, tmp_path, board):
    board.in_review = ["GH-4"]
    ctx = {"dry_run": False}
    assert stages.intake(ctx, cfg, tmp_path, lambda m: None) == "stop"
    assert "GH-4 is waiting for review" in ctx["stop_reason"] and board.calls == []


def test_commit_pushes_a_branch_and_opens_a_pull_request_main_untouched(cfg, tmp_path, board):
    def git(cwd, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                              capture_output=True, text=True).stdout.strip()

    origin, work = tmp_path / "origin.git", tmp_path / "work"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(work))
    (work / "a.txt").write_text("1")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "base")
    git(work, "push", "-q", "origin", "main")
    main_before = git(origin, "rev-parse", "main")
    git(work, "config", "user.name", "t")
    git(work, "config", "user.email", "t@t")
    git(work, "checkout", "-q", "-b", "task/GH-9")
    (work / "a.txt").write_text("2")
    ctx = {"work_dir": str(work), "branch": "task/GH-9", "issue_key": "GH-9", "title": "T", "summary": "S",
           "version": "1.0.0", "run_id": "r", "dry_run": False, "no_push": False,
           "tests_before": {"failed": 1}, "tests_after": {"passed": 2, "failed": 0}}
    stages.commit(ctx, cfg, tmp_path, lambda m: None)
    assert git(origin, "rev-parse", "main") == main_before
    assert git(origin, "rev-parse", "task/GH-9") != main_before
    (_, head, title, body), = board.calls
    assert (head, title) == ("task/GH-9", "GH-9: T") and "Closes #9" in body
    assert ctx["pr_url"].endswith("/pull/1")


@pytest.mark.parametrize("ok", [True, False])
def test_baseline_packages_and_deploys_main(cfg, tmp_path, monkeypatch, ok):
    work = tmp_path / "work"
    (work / "scripts").mkdir(parents=True)
    (work / "VERSION").write_text("1.2.0\n")
    (work / "scripts" / "package.py").write_text(
        "from pathlib import Path\nPath('dist').mkdir()\nPath('dist/mynews-1.2.0.zip').write_text('main')\n")
    cfg.package_dir, cfg.python = tmp_path / "packages", sys.executable
    calls = []
    monkeypatch.setattr(stages, "deployer_call",
                        lambda cfg, tool, args=None: calls.append((tool, args)) or {"ok": ok, "error": "boom"})
    if ok:
        stages.deploy_baseline(cfg, work, lambda m: None)
    else:
        with pytest.raises(StageFailure, match="baseline: boom"):
            stages.deploy_baseline(cfg, work, lambda m: None)
    package = cfg.package_dir / "mynews-1.2.0.zip"
    assert package.read_text() == "main" and calls == [("apply_patch", {"package_path": package.as_posix()})]


def test_ticket_needing_protected_files_is_rejected_at_intake(cfg, tmp_path, monkeypatch, board):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "intake_protected")
    with pytest.raises(StageFailure, match="protected files .*only a person"):
        stages.intake({"dry_run": False}, cfg, tmp_path, lambda m: None)
    assert not (tmp_path / "instructions.md").exists()


# ---- every new test must fail on the old app
def _git_repo_with_tests(tmp_path):
    for cmd in (["init", "-q", "-b", "main"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git", *cmd], cwd=tmp_path, check=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "pytest.ini").write_text("[pytest]\n")   # like mynews: the checkout has a root ini, the base copy of tests/ has none
    (tmp_path / "tests" / "test_old.py").write_text("def test_old():\n    assert True\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=tmp_path, check=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True).stdout.strip()


def test_new_tests_are_those_not_present_at_the_base_commit(cfg, tmp_path):
    cfg.python = sys.executable
    work, scratch = tmp_path / "w", tmp_path / "s"
    work.mkdir()
    (tmp_path / "pytest.ini").write_text("[pytest]\n")   # like orchestrator/pytest.ini above the real run folder
    head = _git_repo_with_tests(work)
    (work / "tests" / "test_old.py").write_text("def test_old():\n    assert False  # edited, not new\n")
    (work / "tests" / "test_new.py").write_text(
        "import pytest\n\ndef test_a():\n    pass\n\n@pytest.mark.parametrize('x', [1, 2])\ndef test_b(x):\n    pass\n")
    assert stages.new_test_ids(cfg, work, head, scratch) == [
        "tests/test_new.py::test_a", "tests/test_new.py::test_b[1]", "tests/test_new.py::test_b[2]"]


@pytest.mark.parametrize("failed, ok", [(["tests/t.py::test_a", "tests/t.py::test_b"], True),
                                        (["tests/t.py::test_a"], False)])
def test_test_before_requires_every_new_test_to_fail(cfg, tmp_path, monkeypatch, failed, ok):
    monkeypatch.setattr(stages, "app_version", lambda cfg: "0.1.0")
    monkeypatch.setattr(stages, "run_tests", lambda *a: {
        "exit_code": 1, "passed": 3, "failed": len(failed), "failed_tests": failed,
        "failed_files": ["tests/t.py"]})
    ctx = {"new_tests": ["tests/t.py::test_a", "tests/t.py::test_b"], "test_files": ["tests/t.py"]}
    if ok:
        stages.test_before(ctx, cfg, tmp_path, lambda m: None)
    else:
        with pytest.raises(StageFailure, match="test_b"):
            stages.test_before(ctx, cfg, tmp_path, lambda m: None)
