#!/usr/bin/env bash
# Smoke test of the compose stack: the backend image starts with its
# dependencies, answers /health and /ready, and serves the runs API with API keys made by
# the operator CLI, roles included. CI runs it after building the images.
#
# Run from the repository root:
#   infrastructure/compose/smoke-test.sh
#
# It uses its own compose project and ports (backend on 18000), so it does not
# touch a development stack, and removes everything it created when it ends.
set -euo pipefail

export COMPOSE_PROJECT_NAME=koreai-smoke
export BACKEND_PORT=${SMOKE_BACKEND_PORT:-18000}
export QDRANT_PORT=${SMOKE_QDRANT_PORT:-16333}
export POSTGRES_PORT=${SMOKE_POSTGRES_PORT:-15432}
export REDIS_PORT=${SMOKE_REDIS_PORT:-16379}
export RUNS_API_ENABLED=true AUTH_MODE=api_keys MEMORY_ENABLED=true
compose=(docker compose -f infrastructure/compose/docker-compose.yml)
base="http://localhost:${BACKEND_PORT}"

finish() {
  status=$?
  if [ "$status" -ne 0 ]; then
    "${compose[@]}" logs backend || true
  fi
  "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  exit "$status"
}
trap finish EXIT

"${compose[@]}" up -d --build --wait --wait-timeout 180 backend

expect() {
  local want=$1 got
  shift
  got=$(curl -s -o /dev/null -w '%{http_code}' "$@")
  if [ "$got" != "$want" ]; then
    echo "FAIL: expected HTTP $want, got $got: curl $*" >&2
    exit 1
  fi
  echo "ok: HTTP $got ${*: -1}"
}

key() {
  "${compose[@]}" exec -T backend \
    python -m app.security keys create --tenant smoke --name "smoke-$1" --role "$1" | tail -n 1
}
viewer=$(key viewer)
admin=$(key admin)

expect 200 "$base/health"
expect 200 "$base/ready"
expect 401 "$base/api/v1/runs"
expect 200 -H "Authorization: Bearer $viewer" "$base/api/v1/runs"
expect 403 -X POST -H "Authorization: Bearer $viewer" -H "Content-Type: application/json" \
  -d '{"objective": "smoke test"}' "$base/api/v1/runs"
expect 403 -H "Authorization: Bearer $viewer" "$base/api/v1/audit"
expect 200 -H "Authorization: Bearer $admin" "$base/api/v1/audit"
expect 200 -H "Authorization: Bearer $admin" "$base/api/v1/usage"
expect 404 -X POST -H "Authorization: Bearer $admin" "$base/api/v1/runs/none/cancel"
echo "Smoke test passed."
