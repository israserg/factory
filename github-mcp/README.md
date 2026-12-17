# github-mcp

GitHub issues on one project board, as a small client (`github_client.py`) used by the orchestrator and as a stdio MCP server (`server.py`) used by the agents.

| Tool | What |
|---|---|
| `list_todo(status="Backlog", limit=20)` | open tickets in a status, oldest first |
| `get_issue(key)` | title, status, labels, assignees, description, comments |
| `transition_issue(key, to_status)` | move a card by status name |
| `add_comment(key, text)` | comment on the issue |

Assigning is only in the client (`assign` replaces the assignees), so agents cannot do it.

## Rules
- Only issues of the configured repository, written by a trusted author, are listed; comments by others are not passed to agents. The repository is public and ticket text steers code-writing agents.
- Comments are scrubbed of tokens and local paths before posting.

## Setup
1. A bot account that is a collaborator (write) on the repository and on the project.
2. A **classic** token of that account with scopes `project` and `public_repo`: a user-owned project cannot be reached with a fine-grained token.
3. Put it in `factory/.env` as `GITHUB_TOKEN`.
4. The board needs the statuses `Backlog`, `In Progress`, `In Review`, `Done`, `Broken Issue`. The pipeline never sets Done: merging the pull request does.

Optional settings (defaults): `GITHUB_OWNER` (israserg), `GITHUB_REPO` (mynews), `GITHUB_PROJECT` (1, the number in the project URL), `GITHUB_TRUSTED_AUTHORS` (israserg,israserg-bot).

## Test
```
.venv/bin/python -m pytest github-mcp     # offline, mocked HTTP
```
