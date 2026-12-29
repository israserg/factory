# factory

Orchestration for the "task to production" training project: GitHub issue -> Claude agent -> patch -> deploy via MCP -> test -> pull request -> review and merge -> issue Done.

- `github-mcp/`: stdio MCP server for GitHub issues and the project board
- `mcp-deployer/`: long-running HTTP MCP server that patches and restarts `mynews`
- `orchestrator/`: the pipeline driving `claude -p`
- `docs/PLAN.md`: the full plan

The app itself lives in the separate `mynews` repo.

## Working on stockpulse

The pipeline works on `mynews` unless told otherwise. For `stockpulse` (Odoo module, `../stockpulse`):

    docker compose -f rag-service/compose.yaml up -d     # code search used at intake
    ./scripts/start-deployer.sh stockpulse               # Compose deployer on 127.0.0.1:8767
    .venv/bin/python orchestrator/run_pipeline.py --app stockpulse --dry-run

The deployed app is on http://localhost:8070 (Compose project `stockpulse-live`). What differs per app is in
`orchestrator/apps.py` and `orchestrator/prompts/stockpulse/`. The web console only handles `mynews`.
