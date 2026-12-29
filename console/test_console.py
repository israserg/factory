"""Offline tests for the run console: the real pipeline is replaced by fake_pipeline.py."""
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app as console

HERE = Path(__file__).parent
HOST = {"host": "127.0.0.1:8800"}
POST = {**HOST, "x-console": "1"}


def make(tmp_path):
    runner = console.Runner(lambda dry, app: [sys.executable, "-u", str(HERE / "fake_pipeline.py"), "--app", app]
                            + (["--dry-run"] if dry else []), HERE)
    return runner, TestClient(console.create_app(runner), base_url="http://127.0.0.1:8800")


def wait_finished(c, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        s = c.get("/api/state", headers=HOST).json()
        if s["status"] != "running":
            return s
        time.sleep(0.1)
    raise AssertionError("run did not finish")


def test_translate_gives_friendly_messages():
    t = console.translate
    assert t("[12:00:00] --- stage 1: intake") == {
        "ts": "12:00:00", "level": "step", "text": "[1/7] Picking the ticket from GitHub and analysing it…"}
    assert t("[12:00:01] --- stage 3: test_before")["text"].startswith("[3/7] Running tests against the current app")
    assert t("[12:00:02] task GH-5: Show count")["text"] == "Picked ticket GH-5: Show count"
    assert "2 failed (expected), 4 passed" in t("[12:00:03] tests before: exit 1, 2 failed, 4 passed")["text"]
    bad = t("[12:00:04] tests after: exit 1, 1 failed, 5 passed")
    assert bad["level"] == "error"
    assert t("[12:00:05] FAILED at stage 5 (x): boom")["level"] == "error"
    assert t("plain traceback line")["level"] == "info"   # lines without a timestamp pass through
    broken = t("[12:00:06] GH-8: commented and moved to Broken Issue")
    assert broken["level"] == "error" and "GH-8" in broken["text"] and "Broken Issue" in broken["text"]
    own = t("[12:00:07] GH-8 is In Progress and assigned to israserg-bot")
    assert own["level"] == "ok" and "owner: israserg-bot" in own["text"]


def test_full_run_streams_friendly_log_and_ends_done(tmp_path):
    runner, c = make(tmp_path)
    assert c.post("/api/run", headers=POST, json={}).status_code == 202
    s = wait_finished(c)
    assert s["status"] == "done"
    texts = [l["text"] for l in s["lines"]]
    assert any(t.startswith("[1/7] Picking the ticket") for t in texts)
    assert any(t.startswith("[7/7] Updating GitHub") for t in texts)
    assert "Picked ticket GH-7: Do the thing" in texts
    assert texts[-1] == "Finished successfully."


@pytest.mark.parametrize("mode,status,last", [("stopped", "stopped", "Finished: nothing to do."),
                                              ("failed", "failed", "Finished with errors."),
                                              ("crash", "failed", "Finished with errors.")])
def test_end_states(tmp_path, monkeypatch, mode, status, last):
    monkeypatch.setenv("FAKE_PIPELINE_MODE", mode)
    runner, c = make(tmp_path)
    c.post("/api/run", headers=POST, json={})
    s = wait_finished(c)
    assert s["status"] == status and s["lines"][-1]["text"] == last
    if mode == "crash":
        assert any("exited unexpectedly" in l["text"] for l in s["lines"])


def test_second_run_while_running_is_rejected_and_new_run_clears_log(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PIPELINE_DELAY", "0.3")
    runner, c = make(tmp_path)
    assert c.post("/api/run", headers=POST, json={}).status_code == 202
    assert c.post("/api/run", headers=POST, json={}).status_code == 409
    first_gen = wait_finished(c, 30)["gen"]
    c.post("/api/run", headers=POST, json={"dry_run": True})
    snap = c.get(f"/api/state?since=999&gen={first_gen}", headers=HOST).json()
    assert snap["reset"] is True and snap["gen"] == first_gen + 1      # client told to clear its log
    assert snap["lines"][0]["text"].startswith("Starting the pipeline (dry run")
    wait_finished(c, 30)


def statuses(s):
    return {k: v["status"] for k, v in s["progress"].items()}


def test_progress_row_all_boxes_done_after_a_good_run(tmp_path):
    runner, c = make(tmp_path)
    assert statuses(c.get("/api/state", headers=HOST).json()) == {k: "pending" for k in console.PROGRESS_KEYS}
    c.post("/api/run", headers=POST, json={})
    s = wait_finished(c)
    assert statuses(s) == {k: "done" for k in console.PROGRESS_KEYS}
    assert all(v["t0"] and v["t1"] and v["t1"] >= v["t0"] for v in s["progress"].values())   # timings recorded


def test_progress_row_shows_where_a_run_failed(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PIPELINE_MODE", "failed")
    runner, c = make(tmp_path)
    c.post("/api/run", headers=POST, json={})
    st = statuses(wait_finished(c))
    assert st["prep"] == "done" and all(st[str(i)] == "done" for i in (1, 2, 3, 4))
    assert st["5"] == "failed" and st["6"] == "pending" and st["7"] == "pending" and st["finish"] == "failed"


def test_progress_row_for_nothing_to_do_and_for_a_crash(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PIPELINE_MODE", "stopped")
    runner, c = make(tmp_path)
    c.post("/api/run", headers=POST, json={})
    st = statuses(wait_finished(c))
    assert st["prep"] == "done" and st["1"] == "done" and st["2"] == "pending" and st["finish"] == "stopped"

    monkeypatch.setenv("FAKE_PIPELINE_MODE", "crash")          # dies before the preflight line
    c.post("/api/run", headers=POST, json={})
    st = statuses(wait_finished(c))
    assert st["prep"] == "failed" and st["1"] == "pending" and st["finish"] == "failed"


def test_progress_shows_the_running_box_while_the_pipeline_works(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PIPELINE_DELAY", "0.4")
    runner, c = make(tmp_path)
    c.post("/api/run", headers=POST, json={})
    seen_running = set()
    end = time.time() + 30
    while time.time() < end:
        s = c.get("/api/state", headers=HOST).json()
        seen_running |= {k for k, v in s["progress"].items() if v["status"] == "running"}
        if s["status"] != "running":
            break
        time.sleep(0.1)
    assert {"prep", "1", "2", "3"} <= seen_running      # each box was visibly "running" at some point


def test_dry_run_flag_reaches_the_pipeline(tmp_path):
    runner, c = make(tmp_path)
    c.post("/api/run", headers=POST, json={"dry_run": True})
    s = wait_finished(c)
    assert any("dry_run=True" in l["text"] for l in s["lines"])


def test_incremental_polling_returns_only_new_lines(tmp_path):
    runner, c = make(tmp_path)
    c.post("/api/run", headers=POST, json={})
    s = wait_finished(c)
    again = c.get(f"/api/state?since={s['next']}&gen={s['gen']}", headers=HOST).json()
    assert again["lines"] == [] and again["reset"] is False


def test_guards_block_foreign_pages_and_dns_rebinding(tmp_path):
    runner, c = make(tmp_path)
    assert c.post("/api/run", headers=HOST, json={}).status_code == 403                  # no X-Console header
    assert c.post("/api/run", headers={**POST, "host": "evil.example:8800"}, json={}).status_code == 403
    assert c.get("/api/state", headers={"host": "evil.example"}).status_code == 403
    assert runner.status == "idle"                                                        # nothing started
    assert c.get("/", headers=HOST).status_code == 200


def test_history_is_newest_first_and_skips_broken_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(console, "RUNTIME", tmp_path)
    _, c = make(tmp_path)
    assert c.get("/api/history", headers=HOST).json() == []
    (tmp_path / "history.jsonl").write_text('{"run_id": "a"}\n{"run_id": "b"}\n{"run_')
    assert [r["run_id"] for r in c.get("/api/history", headers=HOST).json()] == ["b", "a"]


def test_stop_and_start_route_to_the_right_action(tmp_path, monkeypatch):
    called = []
    for name in ("start_app", "start_deployer", "stop_app", "stop_deployer"):
        monkeypatch.setattr(console, name, lambda n=name: called.append(n) or {"ok": True, "message": n})
    _, c = make(tmp_path)
    for path in ("start/mynews", "start/deployer", "stop/mynews", "stop/deployer"):
        assert c.post("/api/" + path, headers=POST).status_code == 200
    assert called == ["start_app", "start_deployer", "stop_app", "stop_deployer"]
    assert c.post("/api/stop/github", headers=POST).status_code == 404
    assert c.post("/api/stop/mynews", headers=HOST).status_code == 403


def test_services_cannot_be_stopped_during_a_run(tmp_path, monkeypatch):
    monkeypatch.setattr(console, "stop_app", lambda: pytest.fail("must not be called"))
    runner, c = make(tmp_path)
    runner.status = "running"
    assert c.post("/api/stop/mynews", headers=POST).status_code == 409


def test_stockpulse_choice_reaches_the_pipeline_and_the_services(tmp_path, monkeypatch):
    called = []
    for name in ("start_app", "stop_deployer", "start_rag"):
        monkeypatch.setattr(console, name, lambda *a, n=name: called.append((n, *a)) or {"ok": True, "message": n})
    runner, c = make(tmp_path)
    for path in ("start/stockpulse", "stop/deployer", "start/rag"):
        assert c.post(f"/api/{path}?app=stockpulse", headers=POST).status_code == 200
    assert called == [("start_app", "stockpulse"), ("stop_deployer", "stockpulse"), ("start_rag",)]
    assert c.post("/api/start/rag", headers=POST).status_code == 404               # mynews has no RAG
    assert c.post("/api/run", headers=POST, json={"app": "other"}).status_code == 404
    assert runner.status == "idle"
    c.post("/api/run", headers=POST, json={"app": "stockpulse"})
    assert wait_finished(c)["app"] == "stockpulse"
    assert console.pipeline_command(True, "stockpulse")[-3:] == ["--app", "stockpulse", "--dry-run"]


def test_history_is_split_by_application(tmp_path, monkeypatch):
    monkeypatch.setattr(console, "RUNTIME", tmp_path)
    monkeypatch.setattr(console, "STATE", tmp_path / "state")
    (tmp_path / "state" / "old").mkdir(parents=True)
    (tmp_path / "state" / "old" / "run.json").write_text('{"app": "stockpulse"}')
    (tmp_path / "history.jsonl").write_text('{"run_id": "older"}\n{"run_id": "old"}\n{"run_id": "new", "app": "stockpulse"}\n')
    _, c = make(tmp_path)
    ids = lambda q: [r["run_id"] for r in c.get("/api/history" + q, headers=HOST).json()]
    assert ids("?app=stockpulse") == ["new", "old"] and ids("?app=mynews") == ["older"]


def test_rag_line_is_highlighted():
    line = console.translate("[12:00:00] RAG: 8 pieces of Odoo code: stock/models/stock_move.py")
    assert line["level"] == "rag" and "8 pieces" in line["text"]
