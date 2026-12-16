# KoreAI backend

FastAPI application and Python core for KoreAI (pre-alpha: Phase 1 — Foundation, Phase 2 — Agent Runtime, Phase 3 — Knowledge and Memory and Phase 4 — Tools and Integrations).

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
| `app/api/` | Routers: `GET /health`; `/api/v1/runs`, `/api/v1/conversations`, `/api/v1/knowledge`, `/api/v1/tools`, `/api/v1/approvals` and `/api/v1/integrations/slack` when enabled. |
| `app/core/` | Settings (env vars, `.env`), logging, SQLite helper (`db.py`), tenant ids (`tenancy.py`), outbound address checks (`net.py`). |
| `app/core/llm/` | Model provider abstraction: base interface, Ollama and OpenAI adapters (with tool calling), model selection and fallback, embeddings. |
| `app/observability/` | Request timing middleware (`X-Process-Time-Ms` header + log line). |
| `app/agents/` | Agent execution interface, specialists, Reviewer, Guardian, Browser, registry. |
| `app/orchestration/` | Planner, plans, orchestration engine, execution state. |
| `app/knowledge/` | PDF extraction, chunking, Qdrant vector store, ingestion service, retrieval, citations. |
| `app/memory/` | Conversation memory and task memory (runs) in SQLite. |
| `app/tools/` | Tool registry, permissions, approval policy, executor, approvals, REST connectors, tools file. |
| `app/integrations/slack/` | Slack client, Slack tools, mentions as an entry point, approval buttons, request signatures. |
| `app/security/` | Placeholder, Phase 5. |

The placeholder package only has a docstring saying what it will hold and in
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

Tool calling (Phase 4): `ChatRequest.tools` takes `ToolDefinition`s (name,
description, JSON Schema) and `ChatResponse.tool_calls` returns the calls
the model made; `assistant` messages carry their `tool_calls` and `tool`
messages answer them. Both adapters translate this to their API (OpenAI
`tools` / `tool_calls` with JSON-text arguments, Ollama `tools` / `tool_calls`
with object arguments and `tool_name`). Arguments that are not a JSON object
are kept as `invalid_arguments` so the agent can tell the model. A model
without tool support answers an error from its provider.
Streaming and other providers (Anthropic, Google) are not implemented.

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
(`429` beyond). An unknown `agent` or a blank objective is `422`. Runs still
in flight are cancelled (marked failed) when the server stops. With an
`X-Tenant-ID` header the run works for that tenant (its documents and
conversations) and is listed and readable only with the same header; see
[Knowledge and memory](#knowledge-and-memory-appknowledge-appmemory).

Limits, on purpose:

- Specialists have no code execution. They only call the tools granted to
  them in the tools file (see [Tools and integrations](#tools-and-integrations-apptools-appintegrations));
  without a grant they have none. Only the Researcher searches documents,
  when knowledge is enabled; the other prompts say they have no retrieval
  and forbid invented sources.
- The API key is a shared secret, not per-user authentication or RBAC
  (Phase 5). Any key holder can name any tenant in `X-Tenant-ID`.
- Runs persist only with `MEMORY_ENABLED`. No streaming or retries beyond
  the model router's fallback.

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

Known limits: PDF only; no OCR; PDF parsing is bounded but not sandboxed
(Phase 5); tenants are named by the caller until authentication exists
(Phase 5); no retention policy for conversations and runs; Graph RAG and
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
  `creative`) to tool names or `<connector>.*`. Same for every tenant:
  tenant-level permissions are Phase 5.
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
- API decisions are recorded as `decided_by: "api"`: the key is shared and
  does not identify a person (Phase 5). Slack decisions record the user.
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
  made through the API update the message too.
- `POST /api/v1/integrations/slack/events` and `/interactions` take no API
  key: every request must carry a valid Slack signature less than five
  minutes old (`401` otherwise). They answer within Slack's three seconds
  and do the work afterwards.

Known limits: tool permissions are per agent, not per tenant (Phase 5); the
API key is shared, so API approvals do not identify a person (Phase 5);
approving does not resume the run that asked (the approval holds the
outcome); Slack threads are not mapped to conversations; no
vendor-specific connectors, database tools, marketplace or third-party agent
integrations.

Tests: `tests/tools/`, `tests/integrations/`, `tests/runtime/test_tool_agent.py`,
`tests/llm/test_tool_calling.py`, `tests/test_tools_api.py` and
`tests/test_services.py` use fake tools, mocked HTTP (connectors and the
Slack Web API), a fake DNS resolver and scripted LLMs. No test calls Slack,
a connector or a model.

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
