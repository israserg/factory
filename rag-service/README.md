# rag-service: code search for the pipeline

Searches the source of the Odoo modules that `stockpulse` builds on. MCP over HTTP on `127.0.0.1:8766`.

| Tool | Does |
|---|---|
| `search_code(query, limit)` | hybrid search (BM25 + `bge-small`), best chunk of each of the best files |
| `read_source(path, start, lines)` | more of one indexed file |

## Run

    [ -f .env ] || echo "RAG_TOKEN=$(openssl rand -hex 24)" > .env
    docker compose up -d --build --wait     # the first build embeds the code (about 20 minutes on 4 cores)
    python3 check.py                        # or: python3 check.py "your question"

## Updating

There is no scheduled re-indexing: the Odoo version is pinned. To upgrade, change the image digest in this
`Dockerfile` and in `stockpulse/Dockerfile`, then `docker compose up -d --build`.

Scope is set in `build_index.py`: `stock` and its dependencies, without `base`, `web`, `mail` and tests.
