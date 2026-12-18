# orchestrator

Runs the "task to production" pipeline. The order of stages is plain code; the work inside four of them is done by Claude agents (`claude -p`) with narrow tool allow-lists.

| # | Stage | Who | What |
|---|---|---|---|
| 1 | intake | agent + GitHub MCP | take the oldest Backlog ticket, check it is clear enough to implement, move it to In Progress, assign the bot, write `instructions.md` |
| 2 | implement | code, then agent (edit tools) | fresh clone of mynews, deploy that untouched `main` as the baseline, branch `task/KEY`, implement, add tests, bump VERSION, build the package |
| 3 | test_before | code | run tests against the running OLD app; every new test must fail, and existing tests must not (changed ones may) |
| 4 | deploy | agent + deployer MCP | `apply_patch`, then we verify `/version` ourselves |
| 5 | test_after | code | same tests must pass; otherwise roll back the app |
| 6 | commit | code | commit on the task branch, push it and open a pull request (`Closes #n`); `main` is not touched |
| 7 | close | agent + GitHub MCP | comment with the pull request and test results, move to In Review |

**Tickets** are GitHub issues of `mynews` on a user project board, with keys like `GH-4`. Only open issues written by a trusted author are picked up (see [github-mcp](../github-mcp/README.md)). No title format is required.

**Readiness check (stage 1).** The agent must answer yes to all four, and restate the task, or nothing is implemented: does the ticket say what to change, is the expected result clear, can an HTTP test tell the old app from the new one, can it be done without changing protected files. The code enforces this, not only the prompt. A ready ticket gets a comment with the agent's understanding and assumptions; the run continues without waiting for a reply.

**Failure handling.** Any failure after a ticket is picked, including an unexpected pipeline error, is recorded on it: a comment with the stage and the reason, the bot as assignee, status **Broken Issue** (the issue stays open). If the new version was already live (stage 5 failure) the app is rolled back first. If the move to Broken Issue is impossible, a ticket still in Backlog is parked in In Progress so the next run cannot loop on it. A `--dry-run` never writes to GitHub.

**Ownership.** The picked ticket is assigned to `GITHUB_ASSIGNEE` (default `israserg-bot`, must be a collaborator of the repository), replacing any other assignee.

**Review.** A person merges the pull request, which closes the issue; the project workflow *Item closed* then moves the card to Done. While a ticket is In Review the pipeline takes no new one. The new version already runs locally before the merge; the next run first redeploys `main`, so a rejected or amended pull request leaves nothing behind. To reject a change: close the pull request and move the card out of In Review.

**Protected files.** The implement stage fails if the agent changed `.github/`, `scripts/` or `ci/offline_app.py`. Its tests must also pass on the sample data CI uses (`MYNEWS_OFFLINE=1`).

**Preflight** (before anything is touched): deployer and mynews are up, the Claude login works (one tiny model call), and for real runs the board has the needed statuses and the bot is assignable.

**Secrets.** Agents, their tests and the deployed app do not receive the GitHub or deployer tokens in their environment (agents keep only the Claude login). This is not a sandbox: code an agent runs can still read `factory/.env` from disk.

## Prerequisites
- `factory/.env` with `GITHUB_TOKEN` and `DEPLOYER_TOKEN` (see `.env.example`)
- a Claude login, or `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token` for unattended runs
- deployer running: `scripts/start-deployer.sh`
- a baseline mynews deployed and running on :8000 (stage 3 needs it)
- mynews `origin` reachable (stage 2 clones it; stage 6 pushes to it)

## Usage
```
.venv/bin/python orchestrator/run_pipeline.py --dry-run                 # all stages, no GitHub writes, no push
.venv/bin/python orchestrator/run_pipeline.py                           # full run
.venv/bin/python orchestrator/run_pipeline.py --run-id X --only 3       # re-run one stage from saved state
.venv/bin/python orchestrator/run_pipeline.py --run-id X --from 4       # continue from a stage
.venv/bin/python orchestrator/run_pipeline.py --no-push                 # commit locally only
```
Limits per agent stage (turns, USD budget, timeout) are in `config.py`.

## Run state (`orchestrator/state/<run-id>/`, git-ignored)
`run.json` (context + per-stage status/cost), `pipeline.log`, `instructions.md`, `work/mynews/` (the clone), `test_before.txt`, `test_after.txt`, and per agent stage a folder with `prompt.md`, `mcp.json` (may contain a token), `claude.stdout.json`, `result.json`.

## Test
```
.venv/bin/python -m pytest orchestrator     # offline, uses fake_claude.py instead of the real CLI
```
