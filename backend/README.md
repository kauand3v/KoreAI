# KoreAI backend

FastAPI application and Python core for KoreAI (pre-alpha, Phase 1 — Foundation).

## Run locally

```bash
cd backend
python -m venv .venv
source .venv/bin/activate          # Windows: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
uvicorn app.main:app --reload --port 8000
```

Then open <http://localhost:8000/health> or the interactive docs at <http://localhost:8000/docs>.

## Test and lint

```bash
pytest
ruff check .
ruff format --check .
```

## Layout

| Path | Status |
| --- | --- |
| `app/main.py` | FastAPI app factory (`create_app`) and `app` instance. |
| `app/api/` | Routers. `GET /health` is implemented. |
| `app/core/` | Settings (env vars, `.env`) and logging. |
| `app/core/llm/` | Model provider abstraction: base interface, Ollama and OpenAI adapters, model selection and fallback. |
| `app/observability/` | Request timing middleware (`X-Process-Time-Ms` header + log line). |
| `app/agents/`, `app/orchestration/` | Placeholders, Phase 2. |
| `app/knowledge/`, `app/memory/` | Placeholders, Phase 3. |
| `app/tools/`, `app/integrations/` | Placeholders, Phase 4. |
| `app/security/` | Placeholder, Phase 5. |

Each placeholder package only has a docstring saying what it will hold and in
which roadmap phase. `tests/test_package_layout.py` keeps that layout in place.

## Configuration

| Variable | Purpose | Default |
| --- | --- | --- |
| `ENVIRONMENT` | `development`, `test` or `production` | `development` |
| `LOG_LEVEL` | Python log level | `INFO` |
| `APP_NAME` | Title shown in the OpenAPI docs | `KoreAI` |
| `SERVICE_NAME` | `service` field of `/health` | `koreai-backend` |
| `DEFAULT_MODEL` | Primary model, as `<provider>/<model>` | `ollama/llama3.1` |
| `FALLBACK_MODEL` | Fallback models, comma-separated, tried in order | none |
| `OPENAI_API_KEY` | Enables the `openai` provider | none |
| `OPENAI_BASE_URL` | OpenAI or OpenAI-compatible endpoint | `https://api.openai.com/v1` |
| `OLLAMA_BASE_URL` | Ollama server | `http://localhost:11434` |
| `LLM_TIMEOUT_SECONDS` | Per-request timeout for every provider | `60` |

## Model provider abstraction (`app/core/llm/`)

- `LLMProvider` is the interface every adapter implements (`chat(request, model)`).
  Adapters translate the neutral `ChatRequest` / `ChatResponse` types to their
  provider's API and raise `ProviderError` subclasses, never raw HTTP errors.
- Adapters: `OllamaProvider` (native `/api/chat`, always registered, no
  credentials) and `OpenAIProvider` (Chat Completions, registered only when
  `OPENAI_API_KEY` is set).
- `ModelRouter` picks the model asked for, or `DEFAULT_MODEL`, then tries each
  `FALLBACK_MODEL` in order. Outages, timeouts, 5xx, 429 and auth errors move to
  the next model; an invalid request (other 4xx) is raised without fallback.
  A model whose provider is not configured is refused at startup.
- Each call logs model, latency and token counts. `ChatResponse.usage` carries
  the token counts for the cost tracking planned in Phase 5.

```python
from app.core.llm import ChatRequest, LLMSettings, Message, build_router

router = build_router(LLMSettings.from_env())
response = await router.chat(ChatRequest(messages=[Message(role="user", content="Hi")]))
await router.registry.aclose()
```

Not wired to any HTTP endpoint yet: agents and orchestration (Phase 2) will be
its first callers. Tests in `tests/llm/` use mocked HTTP and make no real calls.
Streaming, tool calling and other providers (Anthropic, Google) are not
implemented.

## `GET /health`

Liveness only: it reports that the API process is up and does not check other services.

```json
{
  "status": "ok",
  "service": "koreai-backend",
  "version": "0.1.0",
  "environment": "development",
  "timestamp": "2026-12-16T00:00:00Z"
}
```
