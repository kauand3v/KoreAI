# Production secrets

Secret files for `docker-compose.prod.yml`, one value per file. The compose
file reads them from `KOREAI_SECRETS_DIR`, by default this directory; nothing
here is committed except this README. In production, prefer a directory outside
the repository checkout, such as `/etc/koreai/secrets`.

The backend sees the whole directory read-only at `/run/secrets`; Redis and
Qdrant get only their own file. An empty file is refused: the backend, Redis
and Qdrant do not start with it.

| File | Needed | Used by |
| --- | --- | --- |
| `redis_password` | always | Redis (`requirepass`) |
| `redis_url` | always | backend (`REDIS_URL_FILE`): `redis://:<redis_password>@redis:6379/0` |
| `qdrant_api_key` | with `--profile knowledge` | Qdrant, and the backend with `QDRANT_API_KEY_FILE` |
| `openai_api_key`, `anthropic_api_key`, `google_api_key` | for each hosted provider you use | backend (`<NAME>_FILE` in `production.env`) |
| `metrics_token` | with `METRICS_ENABLED=true` | backend (`METRICS_TOKEN_FILE`) |
| `slack_bot_token`, `slack_signing_secret` | with Slack | backend (`<NAME>_FILE`) |

Create them in a root shell whose `umask 077` makes every file private from
the moment it exists (a `sudo tee` per file would create them with sudo's own
umask, usually readable by every local user until the `chmod`):

```bash
export KOREAI_SECRETS_DIR=/etc/koreai/secrets
sudo sh -s -- "$KOREAI_SECRETS_DIR" <<'EOF'
set -e
umask 077
install -d -m 755 "$1" && cd "$1"
password=$(openssl rand -hex 32)
printf '%s' "$password" > redis_password
printf 'redis://:%s@redis:6379/0' "$password" > redis_url
openssl rand -hex 32 > qdrant_api_key
openssl rand -hex 32 > metrics_token
printf '%s' 'sk-...' > openai_api_key   # each provider key you use
# The backend runs as uid 10001; Redis and Qdrant read their file as root.
chown 10001:10001 ./* && chmod 400 ./*
EOF
```

To add or change one secret later, keep the same umask:
`sudo sh -c 'umask 077 && cat > "$1"' sh "$KOREAI_SECRETS_DIR/google_api_key"`
(paste the value, then Ctrl-D), then `sudo chown 10001:10001` and
`sudo chmod 400` that file.

Then point the backend at them in `production.env`, for example
`OPENAI_API_KEY_FILE=/run/secrets/openai_api_key`. Runbook:
[docs/deployment.md](../../../docs/deployment.md).
