# Infrastructure

Local development stack for KoreAI (Phases 1 to 3).

## What is here

| Path | Purpose |
| --- | --- |
| `compose/docker-compose.yml` | Starts backend, frontend (Control Center), Qdrant, Postgres, and optionally Ollama. |
| `compose/.env.example` | Optional overrides for ports and backend settings. |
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

The backend keeps its SQLite file (documents registry, conversations, runs)
in the `backend_data` volume at `/data/koreai.db`.

Stop the stack with `down`, or `down -v` to also delete the volumes.

## Security

The Postgres credentials in the compose file (`koreai` / `koreai`) are for local
development only. Never reuse them in production. Do not commit `.env` files.

## Not here yet

The legacy `prototypes/docker/` folder (Redis config, Grafana dashboard)
belongs to the earlier prototypes and is not wired into this stack. Redis, Grafana,
and a production deployment setup are out of scope for Phase 1.
