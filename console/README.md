# console

A one-button web page that runs the task-to-production pipeline and shows friendly progress.

```
scripts/start-console.sh     # http://127.0.0.1:8800   (background, logs in <myflow>/runtime)
scripts/stop-console.sh
.venv/bin/python console/app.py          # or in the foreground
```

- **App switch** (`mynews` / `stockpulse`) at the top chooses what RUN works on (`--app`), which status buttons are shown (stockpulse adds **RAG service**), the app link and the run history. While a run is in progress the switch follows that run.
- **RUN** clears the previous log and starts `orchestrator/run_pipeline.py` as a subprocess. Only one run at a time (a second click while running is rejected).
- The log shows the pipeline's lines translated into plain messages (`[1/7] Picking the ticket from GitHub and analysing it…`, `[3/7] Running tests against the current app (they should fail)…`, ...). Finished runs end with a green/orange/red badge: done / nothing to do / failed.
- **Pipeline row** between the RUN button and the log: connected boxes `Preparing` -> `Step 1 Pick ticket` ... `Step 7 Close ticket` -> `Finish`. Grey = not reached, **blinking green border with a live timer** = running now, solid green with a check and the step duration = done, red = failed (the boxes after it stay grey), orange = nothing to do. The Finish box turns solid green / red / orange. The state is derived by the console from the pipeline's own log lines (`/api/state` returns a `progress` object with a status and start/end time per box). The page is 75% of the window wide (full width below ~1100 px).
- The checkbox **Dry run** passes `--dry-run`: no GitHub ticket changes and no git push (the app is still deployed locally).
- **Start/Stop buttons**: one for mynews and one for the deployer; the label follows the state (a green or red dot) and both are locked while a run is in progress. Starting mynews needs the deployer; stopping it does not. The GitHub MCP has no button: it is a stdio server that the Claude CLI starts for each agent stage.
- **Run history**: the last 50 runs, newest first, from `<myflow>/runtime/history.jsonl` (local, not in git). The pipeline writes one line per run, also for command-line runs; a run whose process is killed leaves no line.
- The page polls `/api/state?since=N&gen=G` about once per second while running (`gen` changes on each new run so the browser knows to clear its log).

## Safety
Bound to `127.0.0.1`. State-changing requests need an `X-Console: 1` header, and every request must carry a local `Host` header, so other web pages open in your browser cannot trigger a run on localhost (cross-site requests cannot set the custom header; DNS rebinding is blocked by the Host check).

## Not included (yet)
No Stop button, and the log is in memory (restarting the console loses it; the full log of every run is in `orchestrator/state/<run-id>/pipeline.log`). Progress inside an agent stage is not visible, only stage start/end, because the agent runs as one `claude -p` call.

## Test
```
.venv/bin/python -m pytest console      # offline, uses fake_pipeline.py
```
