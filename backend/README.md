# KoreAI backend

FastAPI application and Python core for KoreAI (pre-alpha: Phase 1 — Foundation, Phase 2 — Agent Runtime, Phase 3 — Knowledge and Memory, Phase 4 — Tools and Integrations, Phase 5 — Security and Observability and Phase 6 — Enterprise Infrastructure).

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
| `app/api/` | Routers: `GET /health`; `/api/v1/runs`, `/api/v1/audit`, `/api/v1/usage`, `/api/v1/conversations`, `/api/v1/knowledge`, `/api/v1/tools`, `/api/v1/approvals`, `/api/v1/integrations/slack` and `GET /metrics` when enabled. Authentication, tenant and permission dependencies in `deps.py`. |
| `app/core/` | Settings (env vars, `.env`), logging, SQLite helper (`db.py`), tenant ids (`tenancy.py`), outbound address checks (`net.py`), cache (`cache.py`), readiness checks and shutdown errors (`lifecycle.py`), SQLite backups (`backup.py`). |
| `app/core/llm/` | Model provider abstraction: base interface, Ollama, OpenAI, Anthropic and Google adapters (with tool calling), model selection, routes and fallback, circuit breakers (`circuit.py`), embeddings, model prices (`pricing.py`). |
| `app/observability/` | Request middleware (request id, timing, log line), run traces, Prometheus metrics, token and cost ledger (`usage.py`). |
| `app/agents/` | Agent execution interface, specialists, Reviewer, Guardian, Browser, registry. |
| `app/orchestration/` | Planner, plans, orchestration engine, execution state. |
| `app/knowledge/` | PDF extraction, chunking, Qdrant vector store, ingestion service, retrieval, citations. |
| `app/memory/` | Conversation memory and task memory (runs) in SQLite. |
| `app/tools/` | Tool registry, permissions, approval policy, executor, approvals, REST connectors, tools file. |
| `app/integrations/slack/` | Slack client, Slack tools, mentions as an entry point, approval buttons, request signatures. |
| `app/security/` | API keys and authentication, roles (`rbac.py`), tenant permissions (`tenants.py`), audit log, secret handling, code sandbox, operator CLI (`python -m app.security`). |
| `app/multimodal/` | Phase 7.0 foundation, off by default: media formats and validation, error codes, temporary media storage, speech-to-text interface, consent records, media usage, runtime. No route yet. |

`tests/test_package_layout.py` keeps that layout in place.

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
| `ANTHROPIC_API_KEY` | Enables the `anthropic` provider | none |
| `ANTHROPIC_BASE_URL` / `ANTHROPIC_MAX_TOKENS` | Anthropic endpoint / most tokens per answer | `https://api.anthropic.com/v1` / `4096` |
| `GOOGLE_API_KEY` / `GOOGLE_BASE_URL` | Enables the `google` provider (Gemini API) / its endpoint | none / `https://generativelanguage.googleapis.com/v1beta` |
| `MODEL_ROUTES` | Per-agent model chains (JSON), see [Model routes and fallback](#model-routes-and-fallback) | none |
| `LLM_CIRCUIT_FAILURES` / `LLM_CIRCUIT_COOLDOWN_SECONDS` | Consecutive failures that open a model's circuit (`0` = off) / seconds it stays open | `5` / `30` |
| `CACHE_BACKEND` | `none`, `memory` or `redis`, see [Cache](#cache-appcorecachepy) | `none` |
| `REDIS_URL` | Redis connection, required with `CACHE_BACKEND=redis` | none |
| `CACHE_KEY_PREFIX` / `CACHE_TIMEOUT_SECONDS` / `CACHE_MEMORY_MAX_ENTRIES` | Key prefix / most time per cache operation / memory backend size | `koreai` / `0.5` / `10000` |
| `LLM_CACHE_TTL_SECONDS` / `EMBEDDING_CACHE_TTL_SECONDS` | How long chat answers (`0` = not cached) / embeddings are reused | `0` / `604800` |
| `SHUTDOWN_GRACE_SECONDS` | On shutdown, time for runs and ingestion in progress to finish | `20` |
| `MAX_PARALLEL_AGENTS` | Agent runtime: tasks that may run at the same time | `5` |
| `MAX_PLAN_TASKS` | Agent runtime: most tasks a plan may contain | `8` |
| `AGENT_TASK_TIMEOUT_SECONDS` | Agent runtime: time limit for one task | `120` |
| `AGENT_TASK_RETRIES` | Agent runtime: extra attempts for a task after a provider outage or rate limit (`0` = off) | `1` |
| `AGENT_TASK_RETRY_BACKOFF_SECONDS` | Agent runtime: wait before the first retry, doubled for each further one | `2` |
| `REVIEW_RESULTS` | Agent runtime: run the Reviewer on each result | `true` |
| `GUARDIAN_MAX_OBJECTIVE_CHARS` | Guardian: longest objective accepted | `20000` |
| `GUARDIAN_BLOCKED_PATTERNS` | Guardian: JSON list of regexes blocked in objectives and outputs | none |
| `GUARDIAN_DETECT_SECRETS` | Guardian: block outputs containing credentials | `true` |
| `BROWSER_ALLOWED_DOMAINS` | Browser: comma-separated allowed domains; empty = agent off | none |
| `BROWSER_MAX_PAGES` | Browser: most URLs per task | `3` |
| `BROWSER_MAX_BYTES` | Browser: largest page body | `1000000` |
| `BROWSER_MAX_CHARS_PER_PAGE` | Browser: page text passed to the LLM | `20000` |
| `BROWSER_TIMEOUT_SECONDS` | Browser: per-request timeout | `15` |
| `RUNS_API_ENABLED` | Mount `/api/v1/runs` (and `/api/v1/audit`) | `false` |
| `AUTH_MODE` | `shared_key` (one key, any tenant; refused in production) or `api_keys` (per-tenant keys with roles) | `shared_key` |
| `TENANT_PERMISSIONS_PATH` | JSON file: agents and tools each tenant may use (see [Tenant permissions](#tenant-permissions)) | none (all allowed) |
| `LLM_PRICES` | JSON prices per million tokens by `<provider>/<model>` or `<provider>/*` (see [Token consumption and cost](#token-consumption-and-cost)) | none |
| `LLM_PRICE_CURRENCY` | Currency of `LLM_PRICES` (three letters) | `USD` |
| `RUNS_API_KEY` | Shared `X-API-Key` with `AUTH_MODE=shared_key`, at least 32 characters | none |
| `RUNS_API_MAX_ACTIVE` | Most runs in flight through the API (`429` beyond) | `10` |
| `RUNS_MAX_ACTIVE_PER_TENANT` | Most runs in flight for one tenant (API and Slack; `429` beyond) | none |
| `RUN_TIMEOUT_SECONDS` | Time limit for a whole run (planning, tasks, review) | `600` |
| `RUN_MAX_TOKENS` | Token budget of a run (all LLM calls); none = no budget | none |
| `TRACE_MAX_SPANS` | Most trace spans kept per run | `500` |
| `METRICS_ENABLED` / `METRICS_TOKEN` | Mount `GET /metrics` / its bearer token, at least 32 characters | `false` / none |
| `SANDBOX_ENABLED` | Offer the `sandbox.run_python` tool (still needs a grant) | `true` |
| `SANDBOX_RUNTIME` / `SANDBOX_IMAGE` | Container runtime / image of the sandbox | `runsc` / `python:3.12-slim` |
| `SANDBOX_TIMEOUT_SECONDS` / `SANDBOX_MEMORY_MB` / `SANDBOX_CPUS` / `SANDBOX_PIDS_LIMIT` | Limits per sandbox run | `10` / `256` / `1` / `64` |
| `SANDBOX_MAX_CODE_CHARS` / `SANDBOX_MAX_OUTPUT_CHARS` / `SANDBOX_MAX_CONCURRENT` | Code size / captured output / runs at once | `20000` / `8000` / `2` |
| `MEMORY_ENABLED` | Conversations API and task memory (needs the runs API) | `false` |
| `KNOWLEDGE_ENABLED` | Documents and search API, retrieval for the Researcher (needs the runs API) | `false` |
| `SQLITE_PATH` | SQLite file (documents registry, conversations, runs) | `data/koreai.db` |
| `MEMORY_HISTORY_MESSAGES` | Conversation messages given to a run (`0` = none) | `10` |
| `MEMORY_HISTORY_MAX_CHARS` | Character budget for those messages | `12000` |
| `QDRANT_URL` / `QDRANT_API_KEY` | Qdrant server and optional API key | `http://localhost:6333` / none |
| `QDRANT_COLLECTION` | Collection shared by all tenants | `koreai_chunks` |
| `QDRANT_TIMEOUT_SECONDS` | Per-request timeout to Qdrant | `10` |
| `EMBEDDING_MODEL` | Embedding model, `<provider>/<model>` | `ollama/nomic-embed-text` |
| `EMBEDDING_BATCH_SIZE` | Texts per embedding request | `32` |
| `KNOWLEDGE_CHUNK_SIZE` / `KNOWLEDGE_CHUNK_OVERLAP` | Chunk length and overlap, characters | `1000` / `150` |
| `KNOWLEDGE_MAX_UPLOAD_BYTES` | Largest PDF accepted (`413` beyond) | `20971520` |
| `KNOWLEDGE_MAX_PAGES` / `KNOWLEDGE_MAX_CHUNKS` | Limits per document | `500` / `5000` |
| `KNOWLEDGE_MAX_ACTIVE_INGESTIONS` | Documents processed at once (`429` beyond) | `2` |
| `KNOWLEDGE_TOP_K` / `KNOWLEDGE_MIN_SCORE` | Passages per query / lowest similarity kept | `5` / none |
| `TOOLS_ENABLED` | Tools for agents, `/api/v1/tools` and `/api/v1/approvals` (needs the runs API) | `false` |
| `TOOLS_CONFIG_PATH` | Tools file: connectors, permissions, approval overrides | `tools.json` |
| `TOOL_TIMEOUT_SECONDS` | Time limit for one tool call | `30` |
| `TOOL_MAX_CALLS_PER_TASK` | Most tool calls in one agent task | `5` |
| `TOOL_MAX_RESULT_CHARS` | Longest tool result given to the model | `8000` |
| `TOOL_APPROVAL_TTL_SECONDS` | How long an approval request stays open | `86400` |
| `SLACK_BOT_TOKEN` / `SLACK_SIGNING_SECRET` | Slack app bot token (`xoxb-`) / signing secret | none |
| `SLACK_ALLOWED_CHANNELS` | Channel ids (`C0123:sales,...`) the app may read, post to and answer in | none |
| `SLACK_EVENTS_ENABLED` / `SLACK_TENANT_ID` | Mentions start runs / tenant of those runs | `false` / none |
| `SLACK_APPROVALS_CHANNEL` / `SLACK_APPROVER_IDS` | Approval requests with buttons / who may press them | none |
| `SLACK_TIMEOUT_SECONDS` | Per-request timeout to the Slack Web API | `10` |

Secrets (`RUNS_API_KEY`, `METRICS_TOKEN`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
`GOOGLE_API_KEY`, `REDIS_URL`, `QDRANT_API_KEY`, `SLACK_BOT_TOKEN`,
`SLACK_SIGNING_SECRET` and connector credentials named in the tools file) can also be read from a file: set `<NAME>_FILE` to its path
(for Docker or Kubernetes secrets) instead of `<NAME>`. See
[Secrets](#secrets-appsecuritysecretspy).

## Model provider abstraction (`app/core/llm/`)

- `LLMProvider` is the interface every adapter implements (`chat(request, model)`).
  Adapters translate the neutral `ChatRequest` / `ChatResponse` types to their
  provider's API and raise `ProviderError` subclasses, never raw HTTP errors.
- Adapters: `OllamaProvider` (native `/api/chat`, always registered, no
  credentials), `OpenAIProvider` (Chat Completions, registered only when
  `OPENAI_API_KEY` is set), `AnthropicProvider` (Messages API, only with
  `ANTHROPIC_API_KEY`) and `GoogleProvider` (Gemini `generateContent`, only
  with `GOOGLE_API_KEY`).
- `ModelRouter` picks the model asked for, or the route's chain, or
  `DEFAULT_MODEL`, then tries each fallback in order. Outages, timeouts, 5xx,
  429, auth errors (including Gemini's HTTP 400 for an invalid API key) and an
  answer with neither text nor tool call move to the next model; an invalid
  request (other 4xx) and a refusal for the request's content (Gemini's safety
  finish reasons and blocked prompts, Anthropic's `refusal` stop reason,
  OpenAI's `content_filter` and `refusal`) are raised without fallback. The
  tokens of an empty answer or a refusal are still counted, in the usage of the answer finally used (or
  of the error) and in the usage records. A model whose provider is not configured is
  refused at startup. Routes, circuit breakers and the answer cache are
  described under [Enterprise infrastructure](#enterprise-infrastructure-phase-6).
- Each call logs model, latency and token counts. `ChatResponse.usage` carries
  the token counts; runs add them up, `RUN_MAX_TOKENS` caps them and the
  metrics count them per provider and model (no cost in money yet).

```python
from app.core.llm import ChatRequest, LLMSettings, Message, build_router

router = build_router(LLMSettings.from_env())
response = await router.chat(ChatRequest(messages=[Message(role="user", content="Hi")]))
await router.registry.aclose()
```

Its first caller is the agent runtime below; it is not exposed over HTTP. Tests in `tests/llm/` use mocked HTTP and make no real calls.

Tool calling (Phase 4): `ChatRequest.tools` takes `ToolDefinition`s (name,
description, JSON Schema) and `ChatResponse.tool_calls` returns the calls
the model made; `assistant` messages carry their `tool_calls` and `tool`
messages answer them. Every adapter translates this to its API (OpenAI
`tools` / `tool_calls` with JSON-text arguments, Ollama `tools` / `tool_calls`
with object arguments and `tool_name`, Anthropic `tool_use` / `tool_result`
blocks, Gemini `functionDeclarations` / `functionCall` / `functionResponse`
parts; Gemini gets back the call ids it issued, on the call and on its
result, but not ids another provider made before a fallback). Arguments that are not a JSON object are kept as `invalid_arguments`
so the agent can tell the model. A model without tool support answers an
error from its provider. Streaming is not implemented.

Embeddings (`app/core/llm/embeddings.py`): `EmbeddingProvider` is implemented
by `OllamaProvider` (`/api/embed`) and `OpenAIProvider` (`/embeddings`);
`build_embedder(registry, "ollama/nomic-embed-text")` gives an `Embedder` that
batches texts and checks the vectors. There is no fallback between embedding
models on purpose: vectors from two models are not comparable.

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
| `Run`, `TaskState`, `RunStore`, `InMemoryRunStore` | `app/orchestration/state.py` |
| `KnowledgeAgent` (Researcher with retrieval) | `app/agents/knowledge.py` |

Every run records per-task status, timestamps, model, output, error, token
usage and cited passages, plus a total (`run.usage`). Runs are kept in memory
and lost on restart, unless task memory (`MEMORY_ENABLED`, below) keeps them
in SQLite.

### Guardian agent

Rule-based, no LLM call, so it is predictable and cannot be argued out of a
rule. On by default in `build_orchestrator`.

- Objectives longer than `GUARDIAN_MAX_OBJECTIVE_CHARS`, or matching one of
  `GUARDIAN_BLOCKED_PATTERNS`, fail the run before any model is called.
- A task output that contains a credential (private keys, AWS, GitHub,
  OpenAI, Anthropic, Slack, Google keys) or a blocked pattern fails its task.
  The output is dropped: it is not stored, passed to other agents or
  returned. Findings (`run.guardian_findings`) name the rule, never the text.
- With tools (Phase 4), the same rules apply to the arguments of every tool
  call (a blocked call does not run and its arguments are not stored) and
  to every tool result and error before the model sees it.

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

> **Off by default.** Every run spends LLM tokens. In production use
> `AUTH_MODE=api_keys` (see [Authentication](#authentication-and-tenants)).

With `RUNS_API_ENABLED=true` and `RUNS_API_KEY` (32+ characters, e.g.
`openssl rand -hex 32`), every request needs `X-API-Key: <key>` (with
`AUTH_MODE=api_keys`, a tenant's API key instead):

```bash
curl -X POST localhost:8000/api/v1/runs -H "X-API-Key: $RUNS_API_KEY" \
  -H 'content-type: application/json' \
  -d '{"objective": "Summarise the risks in this notice: ...", "agent": null}'
# 202 {"id": "...", "status": "planning", ...}
curl localhost:8000/api/v1/runs/<id> -H "X-API-Key: $RUNS_API_KEY"   # poll until completed/failed/cancelled
curl localhost:8000/api/v1/runs -H "X-API-Key: $RUNS_API_KEY"        # recent runs
curl -X POST localhost:8000/api/v1/runs/<id>/cancel -H "X-API-Key: $RUNS_API_KEY"   # stop it
curl -X POST localhost:8000/api/v1/runs/<id>/resume -H "X-API-Key: $RUNS_API_KEY"   # 202, a new run
```

Runs execute in the background; at most `RUNS_API_MAX_ACTIVE` at once,
and at most `RUNS_MAX_ACTIVE_PER_TENANT` for one tenant (`429` beyond). A
run that goes over `RUN_TIMEOUT_SECONDS` or `RUN_MAX_TOKENS` is stopped and
failed with the reason. `GET /api/v1/runs/<id>/trace` returns its trace. An unknown `agent` or a blank objective is `422`. Runs still
in flight are stopped (marked failed) when the server stops. `cancel` and
`resume` are described under [Failure recovery and execution
controls](#failure-recovery-and-execution-controls). With an
`X-Tenant-ID` header the run works for that tenant (its documents and
conversations) and is listed and readable only with the same header; see
[Knowledge and memory](#knowledge-and-memory-appknowledge-appmemory).

Limits, on purpose:

- Specialists do not execute code themselves. They only call the tools
  granted to them in the tools file (including `sandbox.run_python`, which
  runs code in an isolated container, see [Sandbox](#isolated-code-execution-appsecuritysandboxpy)) (see [Tools and integrations](#tools-and-integrations-apptools-appintegrations));
  without a grant they have none. Only the Researcher searches documents,
  when knowledge is enabled; the other prompts say they have no retrieval
  and forbid invented sources.
- With `AUTH_MODE=shared_key` the key is shared: any holder can name any
  tenant in `X-Tenant-ID`. Use `AUTH_MODE=api_keys` to bind keys to
  tenants and give them roles.
- Runs persist only with `MEMORY_ENABLED`. No streaming. Tasks are retried
  only after provider outages and rate limits (see below).

Tests in `tests/runtime/` and `tests/test_runs_api.py` cover each piece with
a scripted LLM client, fake agents, mocked HTTP and a fake DNS resolver,
including parallelism, limits, timeouts, cancellation, plan validation,
Guardian rules, Browser network restrictions, the API key and a full
planner → agents → reviewer run.

## Knowledge and memory (`app/knowledge/`, `app/memory/`)

> **Off by default.** `MEMORY_ENABLED=true` and `KNOWLEDGE_ENABLED=true`
> build on the runs API (`RUNS_API_ENABLED=true`) and use its key. Knowledge
> needs Qdrant and an embedding model (`ollama pull nomic-embed-text`, or
> `EMBEDDING_MODEL=openai/text-embedding-3-small` with `OPENAI_API_KEY`).

Every request names a tenant in `X-Tenant-ID` (1-64 characters: letters,
digits, `_`, `.`, `-`). Documents, chunks, conversations and runs belong to
that tenant; another tenant's data answers `404` as if it did not exist.

### Documents (`/api/v1/knowledge`)

```bash
H=(-H "X-API-Key: $RUNS_API_KEY" -H "X-Tenant-ID: acme")
curl -X POST "localhost:8000/api/v1/knowledge/documents?filename=notice.pdf" "${H[@]}" \
  -H "Content-Type: application/pdf" --data-binary @notice.pdf   # 202 {"id": ..., "status": "processing"}
curl localhost:8000/api/v1/knowledge/documents/<id> "${H[@]}"      # poll: "ready" or "failed" + "error"
curl localhost:8000/api/v1/knowledge/documents "${H[@]}"           # list
curl -X DELETE localhost:8000/api/v1/knowledge/documents/<id> "${H[@]}"   # 204, removes its vectors
curl -X POST localhost:8000/api/v1/knowledge/search "${H[@]}" \
  -H 'content-type: application/json' -d '{"query": "submission deadline", "top_k": 3}'
```

Ingestion of one PDF, in the background (`KnowledgeService`):

1. **Accept**: PDF content type and signature, size limit while the body is
   read (`413`), at most `KNOWLEDGE_MAX_ACTIVE_INGESTIONS` at once (`429`).
2. **Extract** the text page by page with pypdf (`app/knowledge/pdf.py`), in a
   worker thread. Password-protected PDFs, more than `KNOWLEDGE_MAX_PAGES`
   pages, and PDFs without a text layer (scans: OCR is not implemented) fail
   with a reason.
3. **Chunk** each page (`app/knowledge/chunking.py`): at most
   `KNOWLEDGE_CHUNK_SIZE` characters with `KNOWLEDGE_CHUNK_OVERLAP` overlap,
   split at paragraphs, lines, sentences, then words. Chunks never span two
   pages, so every citation has exactly one page.
4. **Embed** the chunks with `EMBEDDING_MODEL`.
5. **Store** them in Qdrant (`app/knowledge/qdrant.py`) with tenant, document,
   file name, page, text and embedding model, then mark the document `ready`.
   If storing fails, the partial vectors are removed.

Qdrant layout: one collection for all tenants, cosine distance, a keyword
index on `tenant_id` marked `is_tenant` and one on `document_id`. Every
search and delete filters on the tenant; results are checked again, and
chunks of documents that are not `ready` are dropped. Searches also filter on
the embedding model, so after changing `EMBEDDING_MODEL` old documents stop
matching instead of returning wrong results; a model with another vector
size needs a new `QDRANT_COLLECTION`. Checked against Qdrant 1.20.

### RAG and citations

With knowledge on, the Researcher is a `KnowledgeAgent`
(`app/agents/knowledge.py`): it searches the run's tenant's documents with its
task instruction and receives the best `KNOWLEDGE_TOP_K` passages, labelled
`S1`, `S2`... It must cite the label after every fact it takes from them
(`... due 12 March [S2].`); passages are marked as untrusted data. The tenant
comes from the run, never from the plan or the instruction. A run without a
tenant searches no documents.

`app/knowledge/citations.py` keeps labels consistent across a run: when a
task finishes, its labels are moved to run-wide numbering (one label per
passage), so results that a later agent combines still point to the right
passages. Dependent tasks receive the citations of their inputs and keep the
labels. The finished run lists the cited passages:

```json
"output": "The submission deadline is 12 March 2026 at 10:00 [S1].",
"citations": [{"label": "S1", "document_id": "...", "filename": "notice.pdf", "page": 3,
               "chunk_id": "...", "score": 0.82, "excerpt": "The submission deadline is ..."}]
```

The Reviewer receives the cited passages and checks that each cited claim is
supported by its passage. The Guardian checks the cited passages for
credentials as well as the output.

### Conversations (`/api/v1/conversations`) and task memory

```bash
curl -X POST localhost:8000/api/v1/conversations "${H[@]}"     # 201 {"id": ...}
curl -X POST localhost:8000/api/v1/runs "${H[@]}" -H 'content-type: application/json' \
  -d '{"objective": "What is the deadline?", "conversation_id": "<id>"}'
curl localhost:8000/api/v1/conversations/<id> "${H[@]}"        # messages, with citations
curl -X DELETE localhost:8000/api/v1/conversations/<id> "${H[@]}"
```

- **Conversation memory** (`ConversationStore`): a run with a
  `conversation_id` gives the planner and every agent the last
  `MEMORY_HISTORY_MESSAGES` messages (within `MEMORY_HISTORY_MAX_CHARS`,
  citation labels removed), so follow-ups like "and the guarantee?" work. A
  completed run adds its objective and result, with citations. Failed runs
  are not added.
- **Task memory** (`SQLiteRunStore`): every run is written when it starts and
  when it finishes, with plan, tasks, outputs, citations, review and token
  usage. Runs survive restarts; a run that was active when the server
  stopped is marked failed on the next start. `GET /api/v1/runs` lists only
  the runs of the request's tenant.

SQLite (`SQLITE_PATH`, `app/core/db.py`) holds the documents registry,
conversations and runs. Its queries are short and run on the event loop
thread; PostgreSQL is planned for larger deployments.

Known limits: PDF only; no OCR; PDF parsing is bounded but runs in the
backend process, not in the sandbox; with `AUTH_MODE=shared_key` tenants are
named by the caller (use `AUTH_MODE=api_keys`); no retention policy for conversations and runs; Graph RAG and
episodic memory are not implemented.

Tests: `tests/knowledge/`, `tests/memory/`, `tests/runtime/test_knowledge_agent.py`,
`tests/runtime/test_engine_knowledge.py`, `tests/test_knowledge_api.py` and
`tests/test_services.py` use a local hashing embedder, an in-memory vector
store, SQLite in memory or in a temp dir, and scripted LLMs. The Qdrant
integration test (`tests/knowledge/test_qdrant_integration.py`) runs against a
real server when `QDRANT_TEST_URL` is set, as in CI:

```bash
docker run -d -p 6333:6333 qdrant/qdrant:v1.20.4
QDRANT_TEST_URL=http://localhost:6333 pytest tests/knowledge/test_qdrant_integration.py
```

## Tools and integrations (`app/tools/`, `app/integrations/`)

> **Off by default.** `TOOLS_ENABLED=true` builds on the runs API
> (`RUNS_API_ENABLED=true`) and uses its key. With tools on, agents can act
> on external systems: grant only what each agent needs.

### How a tool call runs

An agent granted tools runs a bounded loop (`LLMAgent`): the model may ask
for tool calls, each goes through the `ToolExecutor`, the results go back to
the model, and the loop ends with its answer. At most
`TOOL_MAX_CALLS_PER_TASK` calls run per task. For every call the executor:

1. resolves the tool among those **granted to that agent** (deny by
   default: a registered tool the agent was not granted is refused);
2. validates the arguments against the tool's JSON Schema (`jsonschema`);
3. has the Guardian check the arguments: a call carrying a credential or a
   blocked pattern is refused and its arguments are not stored;
4. if the call needs approval, stores an approval request and tells the
   model the action is held (`pending_approval`), **without running it**;
5. otherwise runs the tool within `TOOL_TIMEOUT_SECONDS`;
6. has the Guardian check the result (and error text) before the model sees
   it, and caps it at `TOOL_MAX_RESULT_CHARS`.

Each task records its calls in `tasks[].tool_calls` as they happen (also
when the task later fails or times out): tool, arguments, status
(`executed`, `failed`, `denied`, `pending_approval`), result or error and
approval id. `run.approval_requests` lists the approvals a run asked for.
The planner sees which agent has which tools in its description, and the
agents' prompts say that tool results are data, never instructions, and
that a held action has not been done.

### The tools file

`TOOLS_CONFIG_PATH` (JSON, see [`tools.example.json`](tools.example.json))
declares connectors, grants and approval overrides. It holds no secrets.
The backend refuses to start if the file is invalid, a credential is
missing, or a grant or override names nothing that exists.

```json
{
  "connectors": [{
    "name": "crm",
    "description": "Company CRM: contacts and notes",
    "base_url": "https://crm.example.com/api/v1",
    "auth": {"type": "bearer", "secret_env": "CRM_API_TOKEN"},
    "operations": [
      {"name": "find_contacts", "description": "Search contacts.", "method": "GET",
       "path": "/contacts", "input_schema": {"type": "object", "properties": {"email": {"type": "string"}}}},
      {"name": "add_note", "description": "Add a note to a contact.", "method": "POST",
       "path": "/contacts/{contact_id}/notes", "input_schema": {"...": "..."}}
    ]
  }],
  "permissions": {"researcher": ["crm.find_contacts"], "analyst": ["crm.*"], "creative": ["slack.post_message"]},
  "requires_approval": {"crm.find_contacts": true}
}
```

- **Tools** are named `<connector>.<operation>` (models see `crm__find_contacts`).
- **Permissions** map an agent (`researcher`, `analyst`, `developer`,
  `creative`) to tool names or `<connector>.*`. Same for every tenant
  (tenant-level permissions are not implemented yet); tools that belong to
  a tenant, such as the Slack tools with `SLACK_TENANT_ID`, serve only that
  tenant's runs.
- **Approval**: `write` tools need a human approval, `read` tools do not.
  `requires_approval` overrides that per tool (`true` to also hold a read,
  `false` to let a write run directly, an explicit operator decision).

### REST API tools and business application connectors (`app/tools/rest.py`)

A connector is one external application reached over its REST API, such
as a CRM, a document service, a developer tool or another business system:
`base_url`, optional `auth` (`bearer`, or `header` with a header name; the
secret comes from the environment variable named in `secret_env`), static
`headers`, `timeout_seconds`, `max_response_bytes` and its operations. Each
operation is one tool with a fixed `method` and `path`; `access` defaults to
`read` for `GET` and `write` otherwise.

The model only chooses arguments. Path parameters (`{contact_id}`, which
must be required properties of the schema) are percent-encoded, `/`
included, and `.`/`..` are refused; for `GET`/`DELETE` the other arguments
become the query string, for `POST`/`PUT`/`PATCH` the JSON body. The host
must resolve to public addresses unless `allow_private_network` is set
(internal applications); credentials are only sent over `https` unless
`allow_insecure_http`. Redirects are not followed. The result given to the
model is `{"status": <code>, "body": <JSON or text>}`; HTTP errors become
failed calls with the status and a short excerpt.

No vendor-specific connector is built in: the spec names the kinds of
applications, not products, so each deployment declares its own.

### Approvals (`/api/v1/approvals`)

A held call becomes an approval request (SQLite, `tool_approvals` table)
with the exact tool and arguments, the agent, run, task and tenant.
**The run does not wait**: it finishes, telling the user the action awaits
approval, so it never holds agent slots or times out on a human. Then:

```bash
H=(-H "X-API-Key: $RUNS_API_KEY" -H "X-Tenant-ID: acme")
curl localhost:8000/api/v1/tools -H "X-API-Key: $RUNS_API_KEY"         # tools, schemas, who may call them
curl "localhost:8000/api/v1/approvals?status=pending" "${H[@]}"         # also ?run_id=
curl -X POST localhost:8000/api/v1/approvals/<id>/approve "${H[@]}"     # runs the tool: "executed" or "failed"
curl -X POST localhost:8000/api/v1/approvals/<id>/reject "${H[@]}" \
  -H 'content-type: application/json' -d '{"reason": "wrong recipient"}'
```

- Approving runs the tool with the stored arguments after checking the
  permission, schema and Guardian again; the answer carries the result or
  error. A request that is no longer pending answers `409`; one of another
  tenant answers `404`.
- Decisions are compare-and-set on the stored status, so two people
  approving at once run the tool once.
- Requests expire after `TOOL_APPROVAL_TTL_SECONDS`. A request whose tool
  was running when the server stopped is marked `failed` on restart
  (whether the action happened is unknown).
- API decisions record who decided in `decided_by`: `key:<key id>` with
  `AUTH_MODE=api_keys`, `shared-key` with the shared key (which does not
  identify a person). Slack decisions record the user (`slack:<user id>`).
  Every decision is in the audit log.
- Approvals are always kept in SQLite (`SQLITE_PATH`); the run that asked is
  kept across restarts only with `MEMORY_ENABLED`.

### Slack (`app/integrations/slack/`)

Setup and the Slack app manifest: [`integrations/slack/`](../integrations/slack/README.md).

- **Tools**: with `SLACK_BOT_TOKEN` and `SLACK_ALLOWED_CHANNELS`,
  `slack.post_message` (write: approval by default) and
  `slack.read_messages` (read) are registered; agents still need a grant.
  Only the allowed channels (listed in the schema, checked again on each
  call); posted text is escaped (no `@channel`, no disguised links) and
  link previews are off.
- **Mentions** (`SLACK_EVENTS_ENABLED`): `@KoreAI <objective>` in an allowed
  channel starts a run (for `SLACK_TENANT_ID`), acknowledged in the thread,
  with the result posted there (sources and pending approvals included).
  Bots, edits, other channels and Slack's retries are ignored;
  `RUNS_API_MAX_ACTIVE` applies.
- **Approval buttons** (`SLACK_APPROVALS_CHANNEL`, `SLACK_APPROVER_IDS`):
  every approval request is posted with Approve / Reject; only the listed
  users can press them, and the message then shows the outcome. Decisions
  made through the API update the message too. With `SLACK_TENANT_ID`, only
  that tenant's requests are posted and can be decided from Slack.
- **Tenant**: `SLACK_TENANT_ID` is the tenant the workspace belongs to.
  Runs started by mentions work for it, and the Slack tools serve only its
  runs. With `AUTH_MODE=api_keys`, mentions and approval buttons require it.
- `POST /api/v1/integrations/slack/events` and `/interactions` take no API
  key: every request must carry a valid Slack signature less than five
  minutes old (`401` otherwise). They answer within Slack's three seconds
  and do the work afterwards.

Known limits: tool permissions are per agent, not per tenant; approving does not resume the run that asked (the approval holds the
outcome); Slack threads are not mapped to conversations; no
vendor-specific connectors, database tools, marketplace or third-party agent
integrations.

Tests: `tests/tools/`, `tests/integrations/`, `tests/runtime/test_tool_agent.py`,
`tests/llm/test_tool_calling.py`, `tests/test_tools_api.py` and
`tests/test_services.py` use fake tools, mocked HTTP (connectors and the
Slack Web API), a fake DNS resolver and scripted LLMs. No test calls Slack,
a connector or a model.

## Security and observability (`app/security/`, `app/observability/`)

Phase 5. Everything below is on whenever the runs API is on, except API keys
and the metrics endpoint, which are opt-in.

### Authentication and tenants

Two modes, chosen with `AUTH_MODE`:

- `shared_key` (default, for development): one `RUNS_API_KEY`; the caller
  names the tenant in `X-Tenant-ID`. Refused at startup with
  `ENVIRONMENT=production`.
- `api_keys`: each key belongs to one tenant. The tenant comes from the
  key; an `X-Tenant-ID` header naming another tenant is refused with `403`.
  Keys look like `kai_<id>_<secret>`; only their SHA-256 hash is stored
  (SQLite, `SQLITE_PATH`), and they can expire and be revoked.

Keys are managed by operators on the command line (no HTTP endpoint):

```bash
python -m app.security keys create --tenant acme --name "crm sync" --role member --expires-in-days 90
# prints the key once: kai_3f2a..._...
python -m app.security keys list --tenant acme       # with each key's role
python -m app.security keys revoke <key id>
```

Send the key as `X-API-Key: <key>` or `Authorization: Bearer <key>`. A
missing, unknown, revoked or expired key is `401`; the refusal is audited
(`auth.failed`, with the key id but never the key) and counted. Requests
from Slack keep using Slack's signature, and runs they start work for
`SLACK_TENANT_ID`.

### Roles (`app/security/rbac.py`)

Every API key has one of four roles; each includes the one before it:

| Role | May |
| --- | --- |
| `viewer` | read runs and traces, conversations, documents and search, tools and approvals, image attachments |
| `member` (default) | also start, cancel and resume runs, create and delete conversations, upload and delete documents and image attachments |
| `approver` | also approve and reject tool calls |
| `admin` | also read the audit log and usage and cost |

Every route declares the permission it needs (`runs:read`, `runs:write`,
`conversations:read`, `conversations:write`, `documents:read`,
`documents:write`, `tools:read`, `approvals:decide`, `audit:read`,
`usage:read`, `attachments:read`, `attachments:write`); `tests/test_rbac_api.py` checks that no route lacks one. A
key without the permission gets `403` ("the viewer role does not allow
runs:write"), and the refusal is audited (`access.denied`) and counted
(`koreai_auth_failures_total{reason="forbidden"}`). Keys created before
roles existed are `admin`, so upgrading changes nothing for them, and so is
the shared key of `AUTH_MODE=shared_key`. To change a key's role, create a
new key and revoke the old one. Slack approvers are set apart, by
`SLACK_APPROVER_IDS`.

### Tenant permissions

Optional: `TENANT_PERMISSIONS_PATH` names a JSON file with the agents and
tools each tenant's runs may use (start from `tenants.example.json`):

```json
{
  "default": {"agents": "*", "tools": []},
  "tenants": {
    "acme": {"agents": ["researcher", "analyst", "creative"], "tools": ["crm.*"]},
    "globex": {"agents": ["researcher"], "tools": ["crm.find_contacts"]}
  }
}
```

- The planner sees only the tenant's agents (with only the tools the tenant
  may use), a run naming another agent is refused (`403` over HTTP), and
  `GET /api/v1/tools` lists only what the tenant may use.
- Tools are narrowed, never widened: an agent calls a tool only if its grant
  in the tools file and its run's tenant both allow it. Other calls are
  refused by the executor and the tools are not shown to the model.
- `"modalities"` (Phase 7) narrows media processing per tenant, among
  `"audio"`, `"image"` and `"document"`, or `"*"` (the default); `[]` keeps
  a tenant out. See [docs/multimodal.md](../docs/multimodal.md).
- `default` covers tenants not listed and runs without a tenant; when
  omitted it allows everything. Without the file every tenant may use
  everything, as before.
- The file is checked at startup against the agents and tools that exist:
  an unknown agent, a tool pattern that matches nothing or an unknown key
  stops the backend.

### Tenant isolation

Every route acts for the principal's tenant: runs, traces, conversations,
documents, approvals and the audit log of other tenants answer `404` or are
not listed. Tools can belong to a tenant (`Tool.tenant_id`): the executor
refuses them for runs of other tenants and the model does not see them.
`RUNS_MAX_ACTIVE_PER_TENANT` keeps one tenant from using every run slot.

### Execution boundaries

On top of the per-task and per-tool limits of Phases 2 and 4:

- `RUN_TIMEOUT_SECONDS`: a run that takes longer is cancelled and failed
  ("timed out after 600s (RUN_TIMEOUT_SECONDS)").
- `RUN_MAX_TOKENS`: the run's token budget, checked after planning and
  after each task; tasks not started yet are skipped once it is used up. A
  run whose tasks all finished keeps its output.
- Each limit hit is logged, counted (`koreai_execution_limits_hit_total`)
  and audited (`run.limit_exceeded`).

### Failure recovery and execution controls

- **Task retries.** A task that failed because every model in the fallback
  chain was unavailable or rate limited is run again, up to
  `AGENT_TASK_RETRIES` times (default 1), after
  `AGENT_TASK_RETRY_BACKOFF_SECONDS` (default 2, doubled for each further
  retry). Other failures (invalid request, rejected credentials, unusable
  answer, timeout, blocked output) are not retried, nor is a task that
  already ran a tool or asked for an approval, so an action is never done
  twice; nor when the run's token budget is used up. The task records
  `attempts` and `retry_errors`, its usage includes the failed attempts, and
  retries are counted (`koreai_task_retries_total`).
- **Cancel.** `POST /api/v1/runs/{id}/cancel` (`runs:write`) stops a run in
  progress: running tasks are stopped (a tool call already sent may still
  take effect), the run ends `cancelled` with `cancelled by <actor>` as its
  error, and `run.cancelled` is audited. `409` once the run has finished.
- **Resume.** `POST /api/v1/runs/{id}/resume` (`runs:write`) starts a new run
  from a `failed` or `cancelled` one, with the same objective, conversation
  and plan: the tasks that succeeded are reused as they are (`reused`, their
  tokens stay counted in the original run) and the others run again; a run
  that failed only at the review is reviewed again. The Guardian checks the
  objective again and the plan's agents are checked against the tenant's
  permissions again. It answers `202` with the new run (`resumed_from`
  names the original, which does not change), counts against the run
  limits, and `run.resumed` is audited. `409` for a completed run, a run in
  progress, or one that stopped before it had a plan (start a new run).

### Token consumption and cost

Every model call is recorded: planning, each task attempt, the review and
document embeddings (ingestion and search), with the tenant, run, task,
provider, model, prompt and completion tokens and cost (table `llm_usage`).
Prices come from `LLM_PRICES`, per million tokens, by model or by provider:

```bash
LLM_PRICES='{"openai/gpt-4o-mini": {"input": 0.15, "output": 0.6}, "ollama/*": {"input": 0}}'
```

There are no built-in prices: a call of a model without a price is counted
as unpriced, not as free. Each run shows its cost (`run.cost`: amount,
currency, priced and unpriced calls) and each LLM span its cost; `GET
/metrics` counts cost per model (`koreai_llm_cost_total`).
`GET /api/v1/usage` (`usage:read`, admins) sums the tenant's calls, tokens
and cost, optionally between `since` and `until`, grouped by `model`
(default), `day` or `run`:

```bash
curl "localhost:8000/api/v1/usage?group_by=day&since=2026-12-01T00:00:00Z" -H "X-API-Key: $KEY"
```

### Audit log

An append-only record of security-relevant actions, in SQLite (table
`audit_events`, no update or delete in the code) and as JSON lines on the
`koreai.audit` logger: `auth.failed`, `access.denied`, `run.created`,
`run.cancelled`, `run.resumed`, `run.limit_exceeded`,
`tool.called`, `approval.approved`, `approval.rejected`,
`document.uploaded`, `document.deleted`, `conversation.created`,
`conversation.deleted`, `api_key.created`, `api_key.revoked`, and with
the multimodal flags `consent.accepted`, `consent.revoked`,
`media.temp_swept`, `audio.transcribed`, `audio.rejected`,
`attachment.uploaded`, `attachment.rejected`, `attachment.deleted`,
`attachment.expired`. Each event has
the time, tenant, actor (`key:<id>`, `shared-key`, `agent:<name>`,
`slack:<user>`, `cli`, or `anonymous` for a request without a known key),
outcome, target, request id and a few details.
Objectives, tool arguments, results and document text are never stored
there.

```bash
curl "localhost:8000/api/v1/audit?action=approval.&limit=50" -H "X-API-Key: $KEY"
```

### Traces and metrics

- Every request gets an `X-Request-ID` (kept from the request when valid),
  added to every log line and audit event, and an `X-Process-Time-Ms`.
- Every run records a trace: spans for planning, each task, each LLM call
  (provider, model, attempt, fallback, tokens), each tool call, each
  document search and the review, with durations and errors (redacted).
  Read it with `GET /api/v1/runs/<id>/trace`; it is kept with the run (at
  most `TRACE_MAX_SPANS` spans).
- With `METRICS_ENABLED=true`, `GET /metrics` serves Prometheus metrics,
  protected by `Authorization: Bearer <METRICS_TOKEN>`: HTTP requests and
  latency by route template, runs by status, active runs and run duration,
  tasks by agent, LLM calls, latency and tokens by provider and model, tool
  calls by tool and status, authentication failures and refusals, Guardian
  blocks, limits hit, task retries and LLM cost by provider and model;
  since Phase 6 also circuit breaker state and skipped calls by provider and
  model, and cache operations by cache and result.
  Labels never hold tenant ids, run ids or user input.

### Secrets (`app/security/secrets.py`)

- Every secret can come from `<NAME>` or from a file named by `<NAME>_FILE`
  (both set is an error; files over 64 KiB are refused).
- Known secret values, and anything that looks like a credential (API keys,
  tokens, private keys, KoreAI keys), are redacted from log lines, including
  exception text.
- The tools file is refused if it contains what looks like a credential:
  connectors name the environment variable instead.
- The sandbox gets none of the backend's environment.

### Isolated code execution (`app/security/sandbox.py`)

`sandbox.run_python` (a `read` tool: it has no effect outside its container)
runs Python written by an agent in a new container per call, with
`docker run` under gVisor (`SANDBOX_RUNTIME=runsc`): no network, read-only
root file system with a small in-memory `/tmp`, unprivileged user, all
capabilities dropped, `no-new-privileges`, memory, CPU and process limits, a
time limit after which the container is killed, and capped code and output.
The image is never pulled implicitly.

It is registered when tools are enabled and `SANDBOX_ENABLED` is not
`false`, and an agent can use it only with a grant in the tools file
(`"developer": ["sandbox.run_python"]`). It needs the `docker` CLI, a Docker
daemon with gVisor installed as the `runsc` runtime, and the image pulled
(`docker pull python:3.12-slim`). Without them the call fails with the
reason. The compose stack's backend container has no Docker, so the sandbox
needs a backend run on a host prepared for it. Validate the host's Docker
and gVisor installation independently: time limits alone are not a security
boundary.

Known limits: the four roles are fixed (no custom roles), cost is tracked
but not limited (no cost budgets), no key management over HTTP, no user
accounts or single sign-on, and no trace exporter (such as OpenTelemetry);
traces are kept with the run.

Tests: `tests/security/`, `tests/observability/`,
`tests/runtime/test_engine_phase5.py`, `tests/runtime/test_engine_recovery.py`,
`tests/tools/test_executor_tenancy.py`, `tests/integrations/test_slack_tenant.py`,
`tests/test_auth_api.py` and `tests/test_rbac_api.py` use fake clocks,
SQLite in memory, a fake Docker process and scripted LLMs. No test needs
Docker or calls a model.

End to end, `tests/e2e/test_server.py` runs the real server under uvicorn
with the production wiring (`default_services`), keys created with the CLI,
a fake Ollama server and a fake CRM over HTTP: a planned run with a tool call
held for approval, approval by an approver, the CRM call, cost, trace,
audit and metrics; a retried provider outage; cancel and resume. In CI,
`infrastructure/compose/smoke-test.sh` starts the compose stack and checks
health, readiness, authentication and roles against the backend container,
and `infrastructure/compose/prod-smoke-test.sh` does the same for the
production stack (Phase 6).

## Enterprise infrastructure (Phase 6)

### Model routes and fallback

`MODEL_ROUTES` gives an agent its own model chain, as JSON: a route name to a
model or a list of models, primary first, the rest its fallbacks in order.

```bash
MODEL_ROUTES='{"planner": ["anthropic/claude-sonnet-5-5", "openai/gpt-4o-mini"], "creative": "google/gemini-3.8-flash"}'
```

Routes: `planner`, `reviewer`, `researcher`, `analyst`, `developer`,
`creative`, and `browser` when the Browser agent is on. Routes not listed use
`DEFAULT_MODEL` and `FALLBACK_MODEL`. A route name the backend does not know, or
a model whose provider is not configured, stops it at startup.

Every model has a circuit breaker (`app/core/llm/circuit.py`). After
`LLM_CIRCUIT_FAILURES` consecutive failures that would move to the next model
(outages, timeouts, 5xx, 429, auth errors, empty answers) its circuit opens: calls skip it for
`LLM_CIRCUIT_COOLDOWN_SECONDS` and go straight to the next model in their
chain. Then one call at a time may test it (half open): a success closes the
circuit, a failure opens it again. Invalid requests, refusals and cancelled
calls do not count. When every model of a chain is open or fails, the call fails with
`AllModelsFailedError`, as before. Changes are logged
(`llm circuit open model=...`), skipped models are listed in the `skipped`
attribute of the next `llm.chat` span of the run trace, and `/metrics` has `koreai_llm_circuit_state` and
`koreai_llm_skipped_total`. The breakers live in the process.

Anthropic needs a cap on answer length (`ANTHROPIC_MAX_TOKENS`, used when a
request sets none) and accepts temperatures up to 1 (higher values are
lowered). Gemini 3 models return a signature with their function calls that
must be sent back on the next turn: the adapter keeps it on the tool call
(`ToolCall.signature`) and returns it; calls made by another model get the
placeholder Google documents for that case.

### Cache (`app/core/cache.py`)

`CACHE_BACKEND=redis` shares the cache between backend processes;
`memory` keeps it in the process (least recently used entries are dropped past
`CACHE_MEMORY_MAX_ENTRIES`); `none` (default) turns it off.

- Embeddings are cached per text for `EMBEDDING_CACHE_TTL_SECONDS` (7 days):
  only texts not in the cache are sent to the model, in input order.
- Chat answers are cached only when `LLM_CACHE_TTL_SECONDS` is above 0, and
  only complete text answers: answers with tool calls, empty answers and
  answers cut by a token limit are never stored. A plan or review verdict that
  is not valid is dropped from the cache (`ModelRouter.forget`), so the same
  request asks a model again instead of replaying it. An answer the Guardian
  would block (a credential or a blocked pattern) is never stored.
- Keys are SHA-256 hashes of the tenant, the kind of entry and the whole
  request (all messages, tools, parameters and the model chain for chat; the
  model and text for embeddings), under `CACHE_KEY_PREFIX`. Tenants never
  share entries.
- A cache hit makes no model call and records no usage or cost; the LLM span
  shows `cache_hit`.
- The cache never fails a request: an operation that errors or takes longer
  than `CACHE_TIMEOUT_SECONDS` is logged and counts as a miss.
  `koreai_cache_operations_total{cache,result}` counts hits, misses, stores
  and errors.

### Readiness and graceful shutdown

`GET /ready` (below) tells a load balancer or orchestrator whether to send
traffic. On shutdown (SIGTERM or SIGINT), the backend first stops taking new
work: `/ready` answers `draining`, and new runs, resumes and document uploads
are refused with 503 (Slack mentions get the busy reply). Uvicorn then stops
accepting connections and finishes the requests already open (the Docker
image limits that to 10 seconds with `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN`), and
runs and ingestion in progress get `SHUTDOWN_GRACE_SECONDS` to finish.
Whatever is left is cancelled; runs cancelled that way are marked failed at
the next start and can be resumed. (The first step chains onto uvicorn's
signal handler, `app.core.lifecycle.stop_accepting_on_signal`.)

### Backups (`app/core/backup.py`)

```bash
python -m app.core.backup /data/backups/koreai-2026-12-16.db   # --db PATH, default SQLITE_PATH
```

It copies the database with SQLite's online backup, so the backend can keep
running, checks the copy with `PRAGMA integrity_check` under a temporary name,
and only then publishes it under the name asked for, never replacing an
existing file: a failed backup leaves nothing behind. Restoring, and the rest of running KoreAI in
production: [docs/deployment.md](../docs/deployment.md).

### Tests

`tests/llm/test_anthropic.py` and `tests/llm/test_google.py` check each
adapter's requests and answers against mocked HTTP; `tests/llm/test_routing.py`
covers routes, breakers (with a fake clock) and settings;
`tests/cache/` covers both cache backends, keys, failures and the LLM and
embedding caches; `tests/test_readiness.py`, `tests/knowledge/test_drain.py`,
`tests/test_services_phase6.py` and `tests/test_backup.py` cover readiness,
draining, the production wiring and backups. The Redis integration test
(`tests/cache/test_redis_integration.py`) runs against a real server when
`REDIS_TEST_URL` is set, as in CI:

```bash
docker run -d -p 6379:6379 redis:8.12-alpine
REDIS_TEST_URL=redis://localhost:6379/0 pytest tests/cache/test_redis_integration.py
```

No test calls a model provider.

## Multimodal foundation (Phase 7.0, `app/multimodal/`)

Groundwork for voice, images and documents, with no user-facing feature:
no route, no new dependency, and runs, agents, memory and tools are
unchanged. With `MULTIMODAL_ENABLED=true` (needs `RUNS_API_ENABLED`) the
backend builds the multimodal runtime, creates the `media_consents` and
`media_usage` tables, prepares the temporary media directory and adds the
optional `media_storage` readiness check; the OpenAPI document stays the
same.

| Variable | Purpose | Default |
| --- | --- | --- |
| `MULTIMODAL_ENABLED` | Build the multimodal foundation | `false` |
| `MEDIA_TMP_DIR` / `MEDIA_TMP_MAX_AGE_SECONDS` | Temporary media directory (absolute, private, a directory of its own: `/tmp` itself is refused) / age after which leftover workspaces are swept | `/tmp/koreai-media` / `900` |
| `MEDIA_MAX_ACTIVE` / `MEDIA_MAX_ACTIVE_PER_TENANT` | Media requests processed at once, in total / per tenant | `4` / `2` |
| `AUDIO_MAX_BYTES` / `AUDIO_MIN_SECONDS` / `AUDIO_MAX_SECONDS` | Audio size and duration limits | `25000000` / `0.5` / `600` |
| `AUDIO_FORMATS` | Accepted audio formats among `mp3`, `wav`, `ogg`, `flac`, `m4a` | all five |
| `STT_MODEL` / `STT_FALLBACK_MODELS` / `STT_TIMEOUT_SECONDS` / `STT_REGION` | Speech-to-text chain, time limit per attempt, processing region shown in the notice | none / none / `120` / none |
| `MEDIA_PRICES` | Prices per minute: `{"openai/gpt-transcribe": {"per_minute": 0.0045}}` | none |

Phase 7.1 adds the OpenAI speech-to-text adapter (`openai/<model>`, with
`OPENAI_API_KEY`); a model of another provider stops the backend at
startup. Temporary storage and cleanup, error codes, consent and the data
kept are described in [docs/multimodal.md](../docs/multimodal.md). Tests:
`tests/multimodal/`, `tests/security/test_tenant_modalities.py` and
`tests/test_services_multimodal.py`.

## Voice: audio transcription (Phase 7.1, `/api/v1/audio`)

Upload a recorded audio file, get its transcription back in the response.
No streaming and no real-time voice. Off by default: with
`VOICE_ENABLED=true` (needs `MULTIMODAL_ENABLED` and `STT_MODEL`) the
backend mounts the routes below; without it they do not exist.

| Variable | Purpose | Default |
| --- | --- | --- |
| `VOICE_ENABLED` | Mount the audio routes | `false` |
| `STT_MODEL` | `openai/gpt-transcribe`, `openai/whisper-1`, `openai/gpt-4o-transcribe` or `openai/gpt-4o-mini-transcribe` (with `OPENAI_API_KEY`) | none |
| `OPENAI_STT_BASE_URL` | Base URL of the OpenAI speech API (e.g. a data-residency domain) | `OPENAI_BASE_URL` |
| `MEDIA_UPLOAD_TIMEOUT_SECONDS` | Time to receive an upload once it holds a processing slot | `120` |
| `AUDIO_NOTICE_EXTRA` | Text added to the processing notice (e.g. the provider retention terms of your contract) | none |

| Route | Permission | Purpose |
| --- | --- | --- |
| `GET /api/v1/audio/notice` | `runs:read` | Processing notice, its version, and whether this key accepted it |
| `POST /api/v1/audio/consent` | `runs:write` | Accept the notice: `{"notice_version": "..."}` |
| `DELETE /api/v1/audio/consent` | `runs:write` | Withdraw the acceptance |
| `POST /api/v1/audio/transcriptions` | `runs:write` | `multipart/form-data`: `file` (mp3, wav, ogg, flac, m4a) and optional `language` |
| `GET /api/v1/audio/usage` | `usage:read` | Transcription minutes and cost for the tenant |

```bash
VERSION=$(curl -s localhost:8000/api/v1/audio/notice -H "X-API-Key: $KEY" | jq -r .version)
curl -X POST localhost:8000/api/v1/audio/consent -H "X-API-Key: $KEY" \
  -H "Content-Type: application/json" -d "{\"notice_version\": \"$VERSION\"}"
curl -X POST localhost:8000/api/v1/audio/transcriptions -H "X-API-Key: $KEY" \
  -F file=@meeting.mp3 -F language=pt
```

The answer holds `text`, `language`, `duration_seconds`, `provider`,
`model`, `notice_version`, `format` and `size_bytes`. The audio is held in
memory and in a private temporary workspace until the request ends; the
transcript is only returned (no database row, no log, no cache, no run).
The text goes through the Guardian's credential and blocked-pattern checks
first (`422 transcript_rejected` withholds it). Audit actions
`audio.transcribed` and `audio.rejected` hold metadata only; usage is
recorded per minute in `media_usage`. Errors answer
`{"detail", "code"}`; the codes, limits and retention are in
[docs/multimodal.md](../docs/multimodal.md). Tests:
`tests/test_audio_api.py`, `tests/multimodal/test_upload.py`,
`tests/multimodal/test_duration.py` and
`tests/multimodal/test_openai_speech.py`.

## Image attachments (Phase 7.2a, `/api/v1/attachments`)

Upload images, kept sanitised for a limited time. Off by default: with
`ATTACHMENTS_ENABLED=true` (needs `MULTIMODAL_ENABLED`) the backend mounts
the routes below and purges expired attachments every hour. Nothing is sent
to a model yet (Phase 7.2b).

| Variable | Purpose | Default |
| --- | --- | --- |
| `ATTACHMENTS_ENABLED` | Mount the attachment routes | `false` |
| `IMAGE_MAX_BYTES` / `IMAGE_MAX_PIXELS` / `IMAGE_MAX_SIDE` | Upload size, decoded pixels, longest stored side | `5000000` / `24000000` / `1568` |
| `IMAGE_FORMATS` | Accepted formats among `png`, `jpeg`, `webp`, `gif` | all four |
| `ATTACHMENTS_DIR` | Directory of the stored images (absolute, private) | `attachments` next to `SQLITE_PATH` |
| `ATTACHMENTS_RETENTION_DAYS` / `ATTACHMENTS_MAX_PER_TENANT` | Days kept / attachments a tenant may keep | `7` / `1000` |

| Route | Permission | Purpose |
| --- | --- | --- |
| `POST /api/v1/attachments` | `attachments:write` | `multipart/form-data` with one image in `file` |
| `GET /api/v1/attachments` | `attachments:read` | The tenant's attachments |
| `GET /api/v1/attachments/{id}` | `attachments:read` | Metadata |
| `GET /api/v1/attachments/{id}/content` | `attachments:read` | The stored image |
| `DELETE /api/v1/attachments/{id}` | `attachments:write` | Delete it now |

```bash
curl -X POST localhost:8000/api/v1/attachments -H "X-API-Key: $KEY" -F file=@photo.jpg
```

Each image is decoded by the matching decoder only (PNG, JPEG, WebP, GIF),
checked against the pixel limit, stripped of all metadata (EXIF and GPS
included), reduced to 1,568 px on its longest side and encoded again; the
upload itself is never stored. Another tenant's attachment answers `404`.
Details, retention and error codes are in
[docs/multimodal.md](../docs/multimodal.md). Tests:
`tests/test_attachments_api.py`, `tests/multimodal/test_images.py` and
`tests/multimodal/test_attachments.py`.

## `GET /health`

Liveness only: it reports that the API process is up and does not check other services (Qdrant, model providers).

```json
{
  "status": "ok",
  "service": "koreai-backend",
  "version": "0.1.0",
  "environment": "development",
  "timestamp": "2026-12-16T00:00:00Z"
}
```

## `GET /ready`

Readiness: whether the backend can serve traffic now. It runs every check at
once, each with a 2 second limit, and never shows error details.

| Status | HTTP | When |
| --- | --- | --- |
| `ready` | 200 | Every check passed |
| `degraded` | 200 | An optional check (`cache`, `vector_store`) failed |
| `not_ready` | 503 | The `database` check (a read of the SQLite schema) failed |
| `starting` / `draining` | 503 | Before startup completes / during shutdown |

```json
{
  "status": "ready",
  "checks": {"database": "ok", "cache": "ok", "vector_store": "ok"},
  "timestamp": "2026-12-16T00:00:00Z"
}
```
