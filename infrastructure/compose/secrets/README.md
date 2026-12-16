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

Create them:

```bash
export KOREAI_SECRETS_DIR=/etc/koreai/secrets
sudo install -d -m 755 "$KOREAI_SECRETS_DIR" && cd "$KOREAI_SECRETS_DIR"
password=$(openssl rand -hex 32)
printf '%s' "$password" | sudo tee redis_password >/dev/null
printf 'redis://:%s@redis:6379/0' "$password" | sudo tee redis_url >/dev/null
openssl rand -hex 32 | sudo tee qdrant_api_key >/dev/null
openssl rand -hex 32 | sudo tee metrics_token >/dev/null
printf '%s' 'sk-...' | sudo tee openai_api_key >/dev/null   # each provider key you use
# The backend runs as uid 10001; Redis and Qdrant read their file as root.
sudo chown 10001:10001 ./* && sudo chmod 400 ./*
```

Then point the backend at them in `production.env`, for example
`OPENAI_API_KEY_FILE=/run/secrets/openai_api_key`. Runbook:
[docs/deployment.md](../../../docs/deployment.md).
