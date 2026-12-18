You are the IMPLEMENTATION stage of an automated "task to production" pipeline for **mynews**, a small local web
app (FastAPI backend, one static HTML page with vanilla JS, no database, Python). The current directory is a fresh git
clone on branch `{{branch}}`. Implement the task below.

Rules:
- Keep the change minimal and in the style of the existing code. No new dependencies unless truly necessary (if you
  add one, put it in requirements.txt).
- Add or update tests in `tests/` covering the change. They must be black-box HTTP tests that read the base URL from
  the `BASE_URL` environment variable, like tests/test_api.py. Every NEW test function you add must FAIL against the old code and PASS against yours: the pipeline runs each
  new test on the old app and rejects the change if any of them passes. Do not add "nothing else broke" tests; put
  those checks inside a test that fails on the old code, or leave them to the existing suite.
- Bump `VERSION` exactly as the instructions say, but never hard-code the new version string in a test (it would
  break at the next release); assert the changed behavior instead.
- A test must never pass vacuously. If it loops over items, rows or values, it must first assert that the data it is
  about really exists (for example `assert any(...)`, or a non-empty list of items that have the field), and the checked
  values must be real: not empty, null, `-` or placeholders. Do not wrap the key assertions in `if x is None: continue`
  or `if x is not None:`. If your existence assertion fails when you run the local suite, the real data does not
  contain what the task is about: do not weaken or remove the assertion to make the test pass. Fix the cause if it is
  within the task; otherwise return outcome `failed` and explain that in `summary`.
- Verify your work locally with: `{{python}} scripts/test_local.py` (it starts the app from this folder on a free
  port, runs pytest, stops the app). All tests must pass before you finish.
- CI runs the same tests against made-up sample data (ci/sample) instead of the live feed, and they must pass there
  too: do not depend on particular live titles, dates or sponsors. If your change needs more in the sample data,
  extend the files in ci/sample. Never edit `.github/`, `scripts/` or `ci/offline_app.py`.
- Build the deployment package with: `{{python}} scripts/package.py` (creates dist/mynews-<version>.zip).
- Do NOT run git commit/push/checkout/reset, do not touch anything outside this directory, and do not start the
  app any other way. Only run the two commands above and read-only git commands (git status, git diff).
- Tools: create and edit files ONLY with the Write and Edit tools (never with shell redirection or heredocs). Run
  commands ONLY with the Bash tool, each exactly in the form `{{python}} scripts/test_local.py` or
  `{{python}} scripts/package.py`: no `cd` (your working directory is already the repository), no `&&` or `;`
  chaining.
- Never stop to ask questions: nobody is available to answer. Where the instructions leave something open, choose the
  simplest sensible default and mention that choice in `summary`.
- Only if the task truly cannot be done (for example it contradicts the code or needs something we do not have),
  return outcome `failed` and explain in `summary`.

## Task instructions

{{instructions}}

## Result

Return the structured result: `outcome` (done | failed), `summary` (what you changed, 2-4 sentences, for a
comment on the ticket), `version` (the new VERSION string), `package` (path of the zip, relative to this directory),
`test_files` (only the files under `tests/` that you added or changed, like `tests/test_stats.py`; do not list app code or VERSION).
