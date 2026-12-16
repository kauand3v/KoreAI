# Infrastructure

Local development stack for KoreAI (Phases 1 to 6), and the production stack (Phase 6).

## What is here

| Path | Purpose |
| --- | --- |
| `compose/docker-compose.yml` | Development: starts backend, frontend (Control Center), Qdrant, Redis, Postgres, and optionally Ollama. |
| `compose/.env.example` | Optional overrides for ports and backend settings. |
| `compose/docker-compose.prod.yml` | Production: released images, secrets in files, Redis and (with `--profile knowledge`) Qdrant behind credentials. See [docs/deployment.md](../docs/deployment.md). |
| `compose/production.env.example` | Backend settings for the production stack; copy to `production.env` (not committed). |
| `compose/secrets/` | Secret files for the production stack (only its README is committed). |
| `compose/smoke-test.sh`, `compose/prod-smoke-test.sh` | Smoke tests of the two stacks, run in CI. |
| `compose/config/` | Mounted read-only at `/config` in the backend: put `tools.json` here (tools and connectors, Phase 4). |
| `compose/connectors.env.example` | Secrets of REST connectors; copy to `connectors.env` (not committed). |
| `../backend/Dockerfile` | FastAPI image (`uvicorn app.main:app`, port 8000, non-root, healthcheck on `/health`, at most 10 s to finish open requests on shutdown). |
| `../frontend/Dockerfile` | Next.js standalone image (port 3000, non-root). |
| `../.github/workflows/ci.yml` | CI: backend lint + tests (with Qdrant and Redis services for the integration tests), frontend lint/typecheck/test/build, compose validation, image builds and both smoke tests. |
| `../.github/workflows/release.yml` | Release: on a `vX.Y.Z` tag, runs CI and publishes both images to GHCR. |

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
| redis | localhost:6379 (loopback only) | Cache for embeddings and, with `LLM_CACHE_TTL_SECONDS`, chat answers; no password and nothing on disk in development |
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

`docker compose stop` gives the backend 40 seconds: up to 10 for open HTTP
requests, then `SHUTDOWN_GRACE_SECONDS` (default 20) for runs and document
ingestion in progress.

## Production

`compose/docker-compose.prod.yml` runs the released images on a server. The
runbook (release, first deployment, upgrades, rollback, backups, restore,
secret rotation, monitoring and scaling limits) is
[docs/deployment.md](../docs/deployment.md).

## Security

The Postgres credentials in the development compose file (`koreai` / `koreai`)
and its password-less Redis are for local development only. Never reuse them in
production. Do not commit `.env`, `connectors.env`, `config/tools.json`,
`production.env` or anything in `secrets/`.

## Not here yet

The legacy `prototypes/docker/` folder (Redis config, Grafana dashboard)
belongs to the earlier prototypes and is not wired into these stacks. Grafana
dashboards and running several backend replicas (which needs PostgreSQL
persistence) are not part of them.
