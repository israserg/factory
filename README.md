# factory

Orchestration for the "task to production" training project: GitHub issue -> Claude agent -> patch -> deploy via MCP -> test -> pull request -> review and merge -> issue Done.

- `github-mcp/`: stdio MCP server for GitHub issues and the project board
- `mcp-deployer/`: long-running HTTP MCP server that patches and restarts `mynews`
- `orchestrator/`: the pipeline driving `claude -p`
- `docs/PLAN.md`: the full plan

The app itself lives in the separate `mynews` repo.
