#!/usr/bin/env bash
# Smoke test of the production stack (docker-compose.prod.yml) with images
# built locally: the stack starts with secrets in files and a read-only backend
# filesystem, /ready sees the database, Redis and Qdrant, Redis and Qdrant
# refuse callers without their password or API key, the operator CLIs work,
# the backend (re)starts while Redis is unhealthy, stops gracefully, and a
# backup restores as docs/deployment.md says. CI runs it after building the
# images.
#
# Run from the repository root, after building koreai/backend:dev and
# koreai/frontend:dev (docker compose -f infrastructure/compose/docker-compose.yml build):
#   infrastructure/compose/prod-smoke-test.sh
#
# It works on a copy of the compose file in a temporary directory, with its own
# compose project and ports, and removes everything it created when it ends.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
cp "$here/docker-compose.prod.yml" "$work/"
mkdir -p "$work/config" "$work/secrets"

password=$(openssl rand -hex 24)
printf '%s' "$password" >"$work/secrets/redis_password"
printf 'redis://:%s@redis:6379/0' "$password" >"$work/secrets/redis_url"
openssl rand -hex 24 >"$work/secrets/qdrant_api_key"
metrics_token=$(openssl rand -hex 32)
printf '%s' "$metrics_token" >"$work/secrets/metrics_token"
# The backend runs as uid 10001; docs/deployment.md tightens this with chown.
chmod 755 "$work/secrets"
chmod 644 "$work/secrets/"*

cat >"$work/production.env" <<'EOF'
RUNS_API_ENABLED=true
MEMORY_ENABLED=true
KNOWLEDGE_ENABLED=true
QDRANT_API_KEY_FILE=/run/secrets/qdrant_api_key
METRICS_ENABLED=true
METRICS_TOKEN_FILE=/run/secrets/metrics_token
EOF

# One project per run: concurrent runs never touch each other's containers.
export COMPOSE_PROJECT_NAME="koreai-prod-smoke-$$"
export KOREAI_VERSION=${SMOKE_VERSION:-dev}
export BACKEND_IMAGE=${SMOKE_BACKEND_IMAGE:-koreai/backend}
export FRONTEND_IMAGE=${SMOKE_FRONTEND_IMAGE:-koreai/frontend}
export BACKEND_PORT=${SMOKE_BACKEND_PORT:-18100}
export FRONTEND_PORT=${SMOKE_FRONTEND_PORT:-13100}
compose=(docker compose -f "$work/docker-compose.prod.yml" --profile knowledge)
base="http://localhost:${BACKEND_PORT}"

finish() {
  status=$?
  if [ "$status" -ne 0 ]; then
    "${compose[@]}" logs backend redis qdrant || true
  fi
  "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$work"
  exit "$status"
}
trap finish EXIT

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

# Waits until /ready answers with this status and exactly these checks.
wait_ready() {
  local status=$1 checks=$2
  for _ in $(seq 60); do
    if curl -sf "$base/ready" | STATUS=$status CHECKS=$checks python3 -c '
import json, os, sys
body = json.load(sys.stdin)
sys.exit(body["status"] != os.environ["STATUS"] or body["checks"] != json.loads(os.environ["CHECKS"]))
' 2>/dev/null; then
      echo "ok: /ready is $status with $checks"
      return 0
    fi
    sleep 2
  done
  fail "/ready never became $status with $checks: $(curl -s "$base/ready")"
}

all_ok='{"database": "ok", "cache": "ok", "vector_store": "ok"}'

expect() {
  local want=$1 got
  shift
  got=$(curl -s -o /dev/null -w '%{http_code}' "$@")
  [ "$got" = "$want" ] || fail "expected HTTP $want, got $got: curl ${*: -1}"
  echo "ok: HTTP $got ${*: -1}"
}

"${compose[@]}" up -d --wait --wait-timeout 180

# Every readiness check answers: database, Redis cache and Qdrant.
wait_ready ready "$all_ok"

expect 200 "$base/health"
expect 200 "http://localhost:${FRONTEND_PORT}/"
expect 401 "$base/api/v1/runs"

# The operator CLIs work on a read-only root filesystem (SQLite lives in /data).
admin=$("${compose[@]}" exec -T backend \
  python -m app.security keys create --tenant smoke --name smoke-admin --role admin | tail -n 1)
expect 200 -H "Authorization: Bearer $admin" "$base/api/v1/runs"
"${compose[@]}" exec -T backend python -m app.core.backup /data/smoke-backup.db
"${compose[@]}" cp backend:/data/smoke-backup.db "$work/restore.db"
[ "$(stat -c %a "$work/restore.db")" = 600 ] || fail "the backup is not private to its owner"
echo "ok: backup written and copied out, readable by its owner only"
# A key created after the backup: the restore at the end must remove it.
later=$("${compose[@]}" exec -T backend \
  python -m app.security keys create --tenant smoke --name after-backup --role admin | tail -n 1)
expect 200 -H "Authorization: Bearer $later" "$base/api/v1/runs"

metrics=$(curl -sf -H "Authorization: Bearer $metrics_token" "$base/metrics")
grep -q '^# TYPE koreai_llm_circuit_state gauge' <<<"$metrics" || fail "circuit metric missing"
echo "ok: /metrics exposes the Phase 6 metrics"

# Redis and Qdrant refuse callers without credentials.
reply=$("${compose[@]}" exec -T redis redis-cli ping 2>&1 || true)
grep -q NOAUTH <<<"$reply" || fail "redis answered without a password: $reply"
echo "ok: redis requires its password"
"${compose[@]}" exec -T backend python -c '
import sys, urllib.error, urllib.request
try:
    urllib.request.urlopen("http://qdrant:6333/collections", timeout=5)
except urllib.error.HTTPError as exc:
    sys.exit(0 if exc.code == 401 else f"qdrant answered {exc.code}")
sys.exit("qdrant answered without an API key")
'
echo "ok: qdrant requires its API key"

# Redis is only a cache: while it fails its healthcheck (here: its password
# changed under it), Compose still recreates the backend, which reports the
# cache as failing instead of waiting for Redis.
"${compose[@]}" exec -T redis sh -c \
  'REDISCLI_AUTH="$(cat /run/secrets/redis_password)" redis-cli CONFIG SET requirepass smoke-rotated' >/dev/null
redis_id=$("${compose[@]}" ps -q redis)
redis_health() { docker inspect -f '{{.State.Health.Status}}' "$redis_id"; }
for _ in $(seq 60); do
  [ "$(redis_health)" = unhealthy ] && break
  sleep 2
done
[ "$(redis_health)" = unhealthy ] || fail "redis did not become unhealthy"
"${compose[@]}" up -d --force-recreate backend || fail "backend not started while redis is unhealthy"
wait_ready degraded '{"database": "ok", "cache": "error", "vector_store": "ok"}'
"${compose[@]}" exec -T redis sh -c \
  'REDISCLI_AUTH=smoke-rotated redis-cli CONFIG SET requirepass "$(cat /run/secrets/redis_password)"' >/dev/null
wait_ready ready "$all_ok"
echo "ok: backend (re)starts while redis is unhealthy"

# SIGTERM: the backend finishes its shutdown (drain, then close) before the
# stop grace period runs out, instead of being killed.
"${compose[@]}" stop backend
grep -q "Application shutdown complete" <<<"$("${compose[@]}" logs backend)" \
  || fail "backend did not finish its shutdown"
echo "ok: backend stopped gracefully"

# Restore, as in docs/deployment.md: the database from the backup, without the
# key created after it.
"${compose[@]}" run --rm --no-deps --user root \
  -v "$work/restore.db:/restore/koreai.db:ro" backend \
  sh -c 'cp /restore/koreai.db /data/koreai.db && chown 10001:10001 /data/koreai.db && rm -f /data/koreai.db-wal /data/koreai.db-shm'
"${compose[@]}" up -d --wait --wait-timeout 120 backend
wait_ready ready "$all_ok"
expect 200 -H "Authorization: Bearer $admin" "$base/api/v1/runs"
expect 401 -H "Authorization: Bearer $later" "$base/api/v1/runs"
echo "ok: the backup restores"
echo "Production smoke test passed."
