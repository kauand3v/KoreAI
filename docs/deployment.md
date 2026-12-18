# Deploying KoreAI (Phase 6)

How to release KoreAI, run it on a server with Docker Compose, upgrade it, back
it up and restore it. Local development uses
[`infrastructure/compose/docker-compose.yml`](../infrastructure/compose/docker-compose.yml)
instead; see [infrastructure/README.md](../infrastructure/README.md).

## What gets deployed

| Piece | Where it comes from |
| --- | --- |
| `ghcr.io/kauand3v/koreai-backend:<version>` | FastAPI backend, built by the release workflow |
| `ghcr.io/kauand3v/koreai-frontend:<version>` | Control Center (Next.js), built by the release workflow |
| [`docker-compose.prod.yml`](../infrastructure/compose/docker-compose.prod.yml) | Backend, Control Center, Redis (cache) and, with `--profile knowledge`, Qdrant |
| `production.env` | Backend settings, from [`production.env.example`](../infrastructure/compose/production.env.example) |
| Secret files | One file per secret, see [`secrets/README.md`](../infrastructure/compose/secrets/README.md) |

The server needs Docker Engine with Docker Compose 2.24 or newer, and a reverse
proxy that terminates TLS: the stack listens on `127.0.0.1` only (backend on
8000, Control Center on 3000).

## Releasing

Releases are Git tags. Pushing a tag `vX.Y.Z` runs
[`.github/workflows/release.yml`](../.github/workflows/release.yml), which runs
the whole CI first and then publishes both images:

```bash
git tag v0.6.0
git push origin v0.6.0
```

| Tag pushed | Image tags published |
| --- | --- |
| `v0.6.0` | `0.6.0`, `sha-<short sha>` |
| `v0.6.0-rc.1` | `0.6.0-rc.1`, `sha-<short sha>` |
| manual run of the workflow on a branch | `sha-<short sha>` |

There is no `latest` or `0.6` tag: deploy an exact version (`KOREAI_VERSION`),
so the backend and the Control Center always come from the same release.

Each image carries an SBOM and a build provenance attestation:

```bash
docker buildx imagetools inspect ghcr.io/kauand3v/koreai-backend:0.6.0 --format '{{ json .Provenance }}'
docker buildx imagetools inspect ghcr.io/kauand3v/koreai-backend:0.6.0 --format '{{ json .SBOM }}'
```

New GHCR packages are private. Either make them public in the package
settings, or log the server in with a token that can read packages:
`docker login ghcr.io -u <user>` (token with `read:packages`).

## First deployment

On the server, from a checkout of the repository at the release tag (only
`infrastructure/compose/` is used):

```bash
cd infrastructure/compose
cp production.env.example production.env      # then edit it
# Create the secret files: see secrets/README.md. For example:
export KOREAI_SECRETS_DIR=/etc/koreai/secrets
export KOREAI_VERSION=0.6.0
docker compose -f docker-compose.prod.yml up -d --wait
# With document knowledge (Qdrant): KNOWLEDGE_ENABLED=true, QDRANT_API_KEY_FILE
# and EMBEDDING_MODEL (e.g. openai/text-embedding-3-small; the default needs an
# Ollama server, which this stack does not run) in production.env, then add
# --profile knowledge.
```

`--wait` returns once every service is up and healthy: Redis answers with its
password and the backend answers `GET /ready`. Then create the first admin key and keep it somewhere safe:

```bash
docker compose -f docker-compose.prod.yml exec backend \
  python -m app.security keys create --tenant acme --name "ops admin" --role admin
```

What the production stack fixes, whatever `production.env` says:
`ENVIRONMENT=production`, `AUTH_MODE=api_keys`, the SQLite path in the
`backend_data` volume, the tools file in `config/`, and the Redis cache. The
backend runs as an unprivileged user on a read-only filesystem (only `/data`
and `/tmp` are writable). Redis requires a password and keeps nothing on disk;
Qdrant requires an API key; both refuse to start if their secret file is
empty. Neither is published outside the stack's network.

Keep `KOREAI_VERSION` and `KOREAI_SECRETS_DIR` in the environment of whoever
runs `docker compose` (for example in a `.env` file next to the compose file,
which Compose reads by itself), so every later command uses the same values.

## Health checks

| Endpoint | Answers | Use it for |
| --- | --- | --- |
| `GET /health` | 200 while the process runs | Liveness: restart the container when it fails |
| `GET /ready` | 200 `ready`, or 200 `degraded` when an optional dependency (cache, Qdrant) fails; 503 `starting`, `draining` or `not_ready` (database unreachable) | Readiness: send traffic only on 200 |

`/ready` lists each check as `ok` or `error` and never includes error details.
A failing cache or Qdrant does not stop the backend: a cache failure counts as
a miss, and document search reports its own errors. Compose starts the backend
once Redis has started, without waiting for it to be healthy, so a Redis outage
never keeps the backend from starting or restarting.

## Voice uploads (optional, Phase 7.1)

With `MULTIMODAL_ENABLED=true` and `VOICE_ENABLED=true` in `production.env`
(plus `STT_MODEL`, e.g. `openai/gpt-transcribe`; the OpenAI key file is
reused), the backend accepts audio uploads at
`POST /api/v1/audio/transcriptions`. See
[multimodal.md](multimodal.md#voice-audio-upload-and-transcription-phase-71).
The reverse proxy then needs, for that path only:

- a request body limit just above `AUDIO_MAX_BYTES` (25 MB by default), for
  example `client_max_body_size 26m;` in nginx or `request_body { max_size
  26MB }` in Caddy; other paths keep the proxy's default;
- a read timeout above the upload time plus `STT_TIMEOUT_SECONDS` (120 s by
  default), for example `proxy_read_timeout 300s;`;
- a client body timeout of its own (nginx `client_body_timeout`), on top of
  the backend's `MEDIA_UPLOAD_TIMEOUT_SECONDS`.

Uploaded audio stays in memory and in `MEDIA_TMP_DIR` (the `/tmp` `tmpfs` of
the backend container) only while its request runs: nothing reaches the
`/data` volume or its backups.

## Image attachments (optional, Phase 7.2a)

With `MULTIMODAL_ENABLED=true` and `ATTACHMENTS_ENABLED=true`, uploaded
images are kept, sanitised, under `/data/attachments` (next to
`SQLITE_PATH`) for `ATTACHMENTS_RETENTION_DAYS` (7 by default) and purged
hourly. See [multimodal.md](multimodal.md#image-attachments-phase-72a).

- Let the proxy pass bodies a little above `IMAGE_MAX_BYTES` (5 MB by
  default) to `POST /api/v1/attachments`.
- The SQLite backup does not contain the images, only their metadata. A
  snapshot of the whole `backend_data` volume does: keep such snapshots no
  longer than the attachment retention you promise.
- Plan disk space for up to `ATTACHMENTS_MAX_PER_TENANT` images per tenant
  (a stored image is usually a few hundred KB).


```bash
docker compose -f docker-compose.prod.yml exec backend \
  python -m app.core.backup /data/backups/before-0.7.0.db     # see Backups
export KOREAI_VERSION=0.7.0
docker compose -f docker-compose.prod.yml pull
docker compose -f docker-compose.prod.yml up -d --wait
```

When the old backend gets the stop signal, it refuses new runs and document
uploads at once (503 over HTTP, the busy reply in Slack), finishes the HTTP
requests already open (up to 10 seconds), and gives runs and ingestion in
progress `SHUTDOWN_GRACE_SECONDS` (default 20) to finish. Runs
still going after that are cancelled; at the next start they are marked failed
("interrupted"), and `POST /api/v1/runs/{id}/resume` runs them again, reusing
the tasks that had succeeded. Compose waits up to 40 seconds
(`stop_grace_period`) before it kills the container: keep
`SHUTDOWN_GRACE_SECONDS` at 30 or less.

## Rolling back

Set `KOREAI_VERSION` back to the previous release and run `up -d --wait` again.
The backend only adds tables and columns, never drops them, but a release may
write data an older one cannot read: if the older backend fails to start or misbehaves,
restore the backup taken before the upgrade.

## Backups

**SQLite** holds everything that cannot be rebuilt: API keys, the audit log,
runs, conversations, approvals, usage and the documents registry. Back it up
while the backend runs, with SQLite's online backup (consistent even during
writes; the copy is checked with `PRAGMA integrity_check`):

```bash
docker compose -f docker-compose.prod.yml exec backend \
  python -m app.core.backup /data/backups/koreai-$(date +%F).db
docker compose -f docker-compose.prod.yml cp \
  backend:/data/backups/koreai-$(date +%F).db ./koreai-$(date +%F).db
```

The command refuses to overwrite an existing file, and a failed backup leaves
no file behind (the copy is checked under a temporary name first). The file is
readable by its owner only (mode 600), also once copied out. Copy backups off the server
and delete old ones from `/data/backups`; they contain API key hashes, audit
data and conversations, so store them as you store the database.

**Qdrant** holds document vectors. They can be rebuilt by uploading the
documents again; to keep them, use Qdrant's snapshot API with its API key.
**Redis** is a cache and needs no backup.

## Restoring

```bash
docker compose -f docker-compose.prod.yml stop backend
docker compose -f docker-compose.prod.yml run --rm --no-deps --user root \
  -v "$PWD/koreai-2026-12-01.db:/restore/koreai.db:ro" backend \
  sh -c 'cp /restore/koreai.db /data/koreai.db && chown 10001:10001 /data/koreai.db && rm -f /data/koreai.db-wal /data/koreai.db-shm'
docker compose -f docker-compose.prod.yml up -d --wait
```

The copy is root's step: the backup you copied out is yours and private (mode
600), so the backend's user (uid 10001) could not read it, and the restored
database is then given back to that user.

Runs that were active in the backup are marked failed ("interrupted") at
start, like after any restart.

## Rotating a secret

Write the new value to its file (with the same permissions, see
[secrets/README.md](../infrastructure/compose/secrets/README.md)) and recreate
the services that read it, as secrets are read at startup:

| Secret | Command |
| --- | --- |
| a provider key, `metrics_token`, Slack secrets | `docker compose -f docker-compose.prod.yml up -d --force-recreate backend` |
| `redis_password` (update `redis_url` too) | `docker compose -f docker-compose.prod.yml up -d --force-recreate redis backend` |
| `qdrant_api_key` | `docker compose -f docker-compose.prod.yml --profile knowledge up -d --force-recreate qdrant backend` |

Qdrant reads its API key only when it starts: recreating the backend alone
would leave the old key valid and the backend unable to reach it.

## Monitoring

With `METRICS_ENABLED=true`, `GET /metrics` (behind
`Authorization: Bearer <METRICS_TOKEN>`) serves Prometheus metrics. Phase 6
adds:

| Metric | Meaning |
| --- | --- |
| `koreai_llm_circuit_state{provider,model}` | 0 closed, 1 half open, 2 open |
| `koreai_llm_skipped_total{provider,model}` | Calls that skipped a model because its circuit was open |
| `koreai_cache_operations_total{cache,result}` | Cache hits, misses, stores and errors, for `llm` and `embedding` |

Logs go to Docker's `json-file` driver, rotated at 5 files of 10 MB per
container.

## Scaling

Run **one backend container per SQLite database**. Run state, cancellation,
recovery at startup and metrics live in the backend process, and SQLite takes
one writer at a time, so a second replica on the same data would mark the
first one's runs as interrupted and split cancellations and metrics between
processes.

Within one container, raise `RUNS_API_MAX_ACTIVE`, `RUNS_MAX_ACTIVE_PER_TENANT`
and `MAX_PARALLEL_AGENTS` as the host and the model providers allow. The Redis
cache already works across processes, so it carries over unchanged.

Several replicas need PostgreSQL persistence (planned) and run coordination
outside the process; neither is part of Phase 6.
