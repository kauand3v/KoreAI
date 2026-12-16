# Infrastructure

Local development stack for KoreAI (Phases 1 to 4).

## What is here

| Path | Purpose |
| --- | --- |
| `compose/docker-compose.yml` | Starts backend, frontend (Control Center), Qdrant, Postgres, and optionally Ollama. |
| `compose/.env.example` | Optional overrides for ports and backend settings. |
| `compose/config/` | Mounted read-only at `/config` in the backend: put `tools.json` here (tools and connectors, Phase 4). |
| `compose/connectors.env.example` | Secrets of REST connectors; copy to `connectors.env` (not committed). |
| `../backend/Dockerfile` | FastAPI image (`uvicorn app.main:app`, port 8000, non-root, healthcheck on `/health`). |
| `../frontend/Dockerfile` | Next.js standalone image (port 3000, non-root). |
| `../.github/workflows/ci.yml` | CI: backend lint + tests (with a Qdrant service for the integration test), frontend lint/typecheck/test/build, compose validation and image builds. |

## Run the stack

From the repository root:

```bash
cp infrastructure/compose/.env.example infrastructure/compose/.env   # optional
docker compose -f infrastructure/compose/docker-compose.yml up -d --build
docker compose -f infrastructure/compose/docker-compose.yml ps
```

| Service | URL | Notes |
| --- | --- | --- |
| backend | http://localhost:8000/health | FastAPI |
| frontend | http://localhost:3000 | Control Center; its server calls the backend at `API_URL=http://backend:8000` |
| qdrant | http://localhost:6333 | Vector database for document chunks, used when `KNOWLEDGE_ENABLED=true` |
| postgres | localhost:5432 | Relational database, not used by the backend yet |

Local models through Ollama are opt-in:

```bash
docker compose -f infrastructure/compose/docker-compose.yml --profile ollama up -d
docker compose -f infrastructure/compose/docker-compose.yml exec ollama ollama pull llama3.1
```

Knowledge also needs an embedding model; with Ollama:

```bash
docker compose -f infrastructure/compose/docker-compose.yml exec ollama ollama pull nomic-embed-text
```

The backend keeps its SQLite file (documents registry, conversations, runs,
approval requests) in the `backend_data` volume at `/data/koreai.db`.

Tools and integrations (Phase 4) are off by default. To turn them on:

```bash
cp backend/tools.example.json infrastructure/compose/config/tools.json   # then edit it
cp infrastructure/compose/connectors.env.example infrastructure/compose/connectors.env
# in infrastructure/compose/.env: RUNS_API_ENABLED=true, RUNS_API_KEY=..., TOOLS_ENABLED=true
```

Slack needs the backend to be reachable from Slack over HTTPS (a tunnel in
development); see `integrations/slack/README.md`.

Stop the stack with `down`, or `down -v` to also delete the volumes.

## Security

The Postgres credentials in the compose file (`koreai` / `koreai`) are for local
development only. Never reuse them in production. Do not commit `.env`,
`connectors.env` or `config/tools.json`.

## Not here yet

The legacy `prototypes/docker/` folder (Redis config, Grafana dashboard)
belongs to the earlier prototypes and is not wired into this stack. Redis, Grafana,
and a production deployment setup are out of scope for Phase 1.
