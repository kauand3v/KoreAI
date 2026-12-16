# KoreAI backend

FastAPI application and Python core for KoreAI (pre-alpha: Phase 1 — Foundation and the core of Phase 2 — Agent Runtime).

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
| `app/api/` | Routers: `GET /health`, and `/api/v1/runs` when enabled. |
| `app/core/` | Settings (env vars, `.env`) and logging. |
| `app/core/llm/` | Model provider abstraction: base interface, Ollama and OpenAI adapters, model selection and fallback. |
| `app/observability/` | Request timing middleware (`X-Process-Time-Ms` header + log line). |
| `app/agents/` | Agent execution interface, specialists, Reviewer, Guardian, Browser, registry. |
| `app/orchestration/` | Planner, plans, orchestration engine, execution state. |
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
| `MAX_PARALLEL_AGENTS` | Agent runtime: tasks that may run at the same time | `5` |
| `MAX_PLAN_TASKS` | Agent runtime: most tasks a plan may contain | `8` |
| `AGENT_TASK_TIMEOUT_SECONDS` | Agent runtime: time limit for one task | `120` |
| `REVIEW_RESULTS` | Agent runtime: run the Reviewer on each result | `true` |
| `GUARDIAN_MAX_OBJECTIVE_CHARS` | Guardian: longest objective accepted | `20000` |
| `GUARDIAN_BLOCKED_PATTERNS` | Guardian: JSON list of regexes blocked in objectives and outputs | none |
| `GUARDIAN_DETECT_SECRETS` | Guardian: block outputs containing credentials | `true` |
| `BROWSER_ALLOWED_DOMAINS` | Browser: comma-separated allowed domains; empty = agent off | none |
| `BROWSER_MAX_PAGES` | Browser: most URLs per task | `3` |
| `BROWSER_MAX_BYTES` | Browser: largest page body | `1000000` |
| `BROWSER_MAX_CHARS_PER_PAGE` | Browser: page text passed to the LLM | `20000` |
| `BROWSER_TIMEOUT_SECONDS` | Browser: per-request timeout | `15` |
| `RUNS_API_ENABLED` | Mount `/api/v1/runs` | `false` |
| `RUNS_API_KEY` | Shared `X-API-Key`, at least 32 characters | none |
| `RUNS_API_MAX_ACTIVE` | Most runs in flight through the API (`429` beyond) | `10` |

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

Its first caller is the agent runtime below; it is not exposed over HTTP. Tests in `tests/llm/` use mocked HTTP and make no real calls.
Streaming, tool calling and other providers (Anthropic, Google) are not
implemented.

## Agent runtime (`app/agents/`, `app/orchestration/`)

```python
from app.core.llm import LLMSettings, build_router
from app.orchestration import OrchestrationSettings, build_orchestrator

router = build_router(LLMSettings.from_env())
orchestrator = build_orchestrator(router, OrchestrationSettings.from_env())

run = await orchestrator.run("Summarise the risks in this notice: ...")  # planned, multi-agent
run = await orchestrator.run("Explain this stack trace: ...", agent="developer")  # single agent
print(run.status, run.output, run.review.verdict if run.review else None)
```

What happens in one run:

1. **Plan.** With `agent=`, the objective goes straight to that agent as a
   one-task plan. Otherwise the Planner asks the LLM for a JSON plan
   (`id`, `agent`, `instruction`, `depends_on` per task) and validates it:
   known agents only, unique ids, no missing or circular dependencies, at most
   `MAX_PLAN_TASKS` tasks. An invalid plan is sent back once with the error.
2. **Dispatch.** A task starts when every task it depends on has succeeded
   and receives their outputs, passed as data and not as instructions.
   Independent tasks run concurrently, at most `MAX_PARALLEL_AGENTS` at once,
   each within `AGENT_TASK_TIMEOUT_SECONDS`. When a task fails, the tasks that
   depend on it are skipped and the run fails.
3. **Aggregate.** The outputs of the tasks nothing depends on form the result.
4. **Verify.** The Reviewer checks the result against the objective and
   returns `{approved, summary, issues}`. A rejected result still completes
   with the verdict attached, so the caller decides what to do with it. If the
   review itself fails, the run fails and keeps the output.

| Piece | Where |
| --- | --- |
| `Agent`, `AgentTask`, `AgentResult` (execution interface) | `app/agents/base.py` |
| `LLMAgent` (one LLM call per task) | `app/agents/llm_agent.py` |
| Researcher, Analyst, Developer, Creative | `app/agents/specialists.py` |
| `ReviewerAgent`, `ReviewVerdict` | `app/agents/reviewer.py` |
| `GuardianAgent`, `GuardianPolicy` | `app/agents/guardian.py` |
| `BrowserAgent`, `SafeFetcher` | `app/agents/browser.py` |
| `Planner`, `Plan` | `app/orchestration/planner.py`, `plan.py` |
| `Orchestrator`, `build_orchestrator` | `app/orchestration/engine.py` |
| `Run`, `TaskState`, `InMemoryRunStore` | `app/orchestration/state.py` |

Every run records per-task status, timestamps, model, output, error and token
usage, plus a total (`run.usage`). Runs are kept in memory only, so they are
lost on restart.

### Guardian agent

Rule-based, no LLM call, so it is predictable and cannot be argued out of a
rule. On by default in `build_orchestrator`.

- Objectives longer than `GUARDIAN_MAX_OBJECTIVE_CHARS`, or matching one of
  `GUARDIAN_BLOCKED_PATTERNS`, fail the run before any model is called.
- A task output that contains a credential (private keys, AWS, GitHub,
  OpenAI, Anthropic, Slack, Google keys) or a blocked pattern fails its task.
  The output is dropped: it is not stored, passed to other agents or
  returned. Findings (`run.guardian_findings`) name the rule, never the text.

### Browser agent

Registered only when `BROWSER_ALLOWED_DOMAINS` is set. The planner sees the
allowed domains in its description and must put full URLs in the
instruction. For each URL the agent fetches the page, converts HTML to text
(scripts and styles dropped) and asks the LLM to extract what the task asks,
citing URLs and treating page text as untrusted data.

Every request is checked: `http`/`https` on default ports only, host in the
allowlist (subdomains included), every resolved address public (no
loopback, private, link-local or metadata addresses), at most 3 redirects
each checked again, `text/html` or `text/plain` only, body capped at
`BROWSER_MAX_BYTES`. It does not run JavaScript. Known gap: the address is
checked before connecting, so DNS rebinding is not prevented; the allowlist
is the main control.

### HTTP access (`/api/v1/runs`)

> **Off by default.** Every run spends LLM tokens, and there is no user
> authentication before Phase 5. Enable it only where you control who can
> reach the backend.

With `RUNS_API_ENABLED=true` and `RUNS_API_KEY` (32+ characters, e.g.
`openssl rand -hex 32`), every request needs `X-API-Key: <key>`:

```bash
curl -X POST localhost:8000/api/v1/runs -H "X-API-Key: $RUNS_API_KEY" \
  -H 'content-type: application/json' \
  -d '{"objective": "Summarise the risks in this notice: ...", "agent": null}'
# 202 {"id": "...", "status": "planning", ...}
curl localhost:8000/api/v1/runs/<id> -H "X-API-Key: $RUNS_API_KEY"   # poll until completed/failed
curl localhost:8000/api/v1/runs -H "X-API-Key: $RUNS_API_KEY"        # recent runs
```

Runs execute in the background; at most `RUNS_API_MAX_ACTIVE` at once
(`429` beyond). An unknown `agent` or a blank objective is `422`. Runs live
in memory and are cancelled (marked failed) when the server stops.

Limits, on purpose:

- Specialists have no tools, document retrieval or code execution (Phases 3
  and 4). Their prompts tell them so and forbid invented sources.
- The Reviewer judges the text only; it cannot check claims against
  documents until citations exist (Phase 3).
- The API key is a shared secret, not per-user authentication, RBAC or
  tenant isolation (Phase 5).
- No persistence, streaming or retries beyond the model router's fallback.

Tests in `tests/runtime/` and `tests/test_runs_api.py` cover each piece with
a scripted LLM client, fake agents, mocked HTTP and a fake DNS resolver,
including parallelism, limits, timeouts, cancellation, plan validation,
Guardian rules, Browser network restrictions, the API key and a full
planner → agents → reviewer run.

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
