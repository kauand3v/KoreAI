# KoreAI

<p align="center">
  <img src="./KoreAI_%20Emblema.webp" alt="KoreAI Banner" width="100%" />
</p>

**An Agentic AI Platform for building, orchestrating, and supervising intelligent agents that use knowledge, tools, and integrations to complete complex tasks.**

> Don't just chat with AI. Put AI to work.

**Status: Pre-alpha | Active development**

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![Node.js](https://img.shields.io/badge/Node.js-20+-339933?logo=nodedotjs&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

---

## Overview

KoreAI is an agentic AI platform designed to transform artificial intelligence from a conversational interface into an execution system. It provides a modular orchestration layer between applications, users, AI models, knowledge sources, and external systems.

Instead of relying on a single model call, KoreAI organizes complex requests into smaller tasks, assigns them to specialized agents, manages context, retrieves relevant knowledge, interacts with external tools, and combines their results into structured, verifiable responses.

The platform is designed to support both simple requests handled by individual agents and complex workflows requiring multiple specialized agents working together. It is intended for businesses, developers, and teams that want to build and operate AI-powered workflows without being locked into a single model provider or application.

## The Problem

A single LLM call is easy. Building a reliable application around LLMs is considerably harder.

- **Complex objectives require coordination.** Requests involving research, analysis, code execution, and reporting often require multi-step planning, execution, and verification rather than a single model response.
- **Fragmented knowledge.** Conversation history, user facts, business documents, databases, and external applications are distributed and must be stored, retrieved, isolated, and cited appropriately.
- **Limited automation.** Traditional chat interfaces can provide recommendations but cannot independently execute authorized workflows.
- **Generated code is untrusted.** Agent-generated code and actions must not be executed directly in the host environment and require security boundaries, explicit permissions, and validation.
- **Provider dependency creates risk.** Applications tied to a single model provider become vulnerable to outages, pricing changes, and model limitations.
- **Agent execution is difficult to observe.** Without structured logs, execution traces, and cost tracking, debugging and auditing AI workflows become difficult.

## The KoreAI Approach

KoreAI introduces an orchestration layer between users, AI models, knowledge sources, and external systems. Its goal is to coordinate the entire lifecycle of an AI task:

1. Receive a user objective.
2. Understand the request and determine its complexity.
3. Create an execution plan.
4. Select appropriate agents and tools.
5. Retrieve relevant knowledge and context.
6. Execute the required operations.
7. Validate the results.
8. Return the final output with execution context and supporting references.

Simple requests can be handled by a single agent. More complex objectives can be delegated to multiple specialized agents. The system operates within configured permissions, execution limits, and human approval policies.

## Core Platform Components

### 1. Orchestration Engine

The central execution layer responsible for coordinating AI workflows.

- Intent and task analysis.
- Task planning and decomposition.
- Agent selection and dispatch.
- Execution state management.
- Result aggregation.
- Workflow error handling.

### 2. Specialized AI Agents

KoreAI is designed to support specialized agents with different responsibilities. The orchestrator decides which capabilities are necessary for each request.

| Agent | Responsibility |
|---|---|
| Planner | Breaks objectives into executable tasks. |
| Researcher | Retrieves and investigates relevant information. |
| Analyst | Analyzes data and identifies patterns. |
| Developer / Coder | Assists with code-related tasks and development workflows. |
| Creative | Produces written and creative outputs. |
| Reviewer | Checks consistency, quality, and supporting evidence. |

Custom agents and specialized agent configurations are part of the platform's intended extensibility.

### 3. Knowledge and Memory

A shared knowledge layer allows agents to work with relevant information across tasks.

- Document ingestion and processing (initial support for PDF, additional formats planned).
- Retrieval-Augmented Generation (RAG).
- Vector search.
- Conversation context.
- Persistent knowledge.
- Tenant-aware information retrieval.
- Source references and document citations.

### 4. Tools and Integrations

KoreAI connects AI agents to external systems through controlled tools and integrations.

- REST APIs.
- Databases.
- Slack.
- CRM systems.
- Document services.
- Business applications.
- Developer tools.

A tool registry defines available actions, input schemas, permissions, and execution boundaries. External actions must respect configured authorization and approval requirements.

### 5. Model and Provider Abstraction

KoreAI avoids unnecessary dependency on a single LLM provider.

- Model abstraction.
- Provider-specific adapters.
- Model selection and routing.
- Fallback strategies.
- Usage tracking.
- Cost monitoring.

Ollama and hosted model providers are potential execution backends.

### 6. Security and Governance

AI agents must operate within explicit boundaries. Security is a core architectural requirement, not an optional feature.

- Tenant isolation.
- Authentication and authorization.
- Tool-level permissions.
- Secret management.
- Execution limits.
- Human approval for sensitive actions.
- Audit logs.
- Sandboxed execution for untrusted code.

### 7. Observability

Every workflow should be understandable and inspectable.

- Execution traces.
- Agent activity.
- Task status.
- Errors and retries.
- Model usage and token consumption.
- Latency measurements.
- Cost tracking.

## Architecture

```mermaid
flowchart TB
    subgraph Clients["Clients"]
        Web["Web UI (Next.js)"]
        REST["REST / WebSocket clients"]
        CLI["CLI (Python)"]
    end

    subgraph Gateway["API Gateway (Node.js + TypeScript)"]
        Auth["JWT Authentication"]
        Rate["Rate Limiting"]
        Validate["Input Validation"]
    end

    subgraph Core["Orchestration Engine (Python 3.11+)"]
        Planner["Task Planner"]
        Dispatcher["Dispatcher"]

        subgraph Agents["Specialized Agent Pool"]
            Researcher["Researcher"]
            Coder["Coder"]
            Analyst["Analyst"]
            Creative["Creative"]
        end
    end

    subgraph Services["Shared Services"]
        Redis[("Redis: Memory + Pub/Sub")]
        Qdrant[("Qdrant: Vector Store")]
        Tools["Tool Registry"]
        LLM["LLM Provider Layer"]
        Sandbox["Sandbox: gVisor"]
    end

    Postgres[("PostgreSQL: Users, Logs, Billing")]

    Web --> Auth
    REST --> Auth
    CLI --> Auth

    Auth --> Rate --> Validate
    Validate -->|"Publish request"| Redis
    Redis -->|"Dispatch request"| Planner

    Planner --> Dispatcher

    Dispatcher --> Researcher
    Dispatcher --> Coder
    Dispatcher --> Analyst
    Dispatcher --> Creative

    Researcher --> Qdrant
    Researcher --> Redis

    Coder --> Sandbox
    Analyst --> Tools

    Tools --> Postgres

    Researcher --> LLM
    Coder --> LLM
    Analyst --> LLM
    Creative --> LLM
    Planner --> LLM

    Gateway --> Postgres

    Planner -->|"Publish result"| Redis
    Redis -->|"Return result / stream"| Gateway
    Gateway --> Web
    Gateway --> REST
    Gateway --> CLI
```

### Request Flow

1. A client submits a request through the REST API, WebSocket interface, CLI, or web application.
2. The API Gateway authenticates the request, applies rate limits, and validates input.
3. The request is published to the orchestration engine through Redis.
4. The Planner analyzes the request and creates a task plan.
5. The Dispatcher assigns tasks to the appropriate specialized agents.
6. Agents use available models, memory systems, document retrieval, tools, and sandboxed execution.
7. The orchestration engine consolidates the results.
8. The final response is returned through the gateway as JSON or a streamed response.

> The diagram above describes the intended platform architecture. It is **not implemented yet** as drawn: today the repository contains a FastAPI backend with a model provider abstraction, the agent runtime, document retrieval and memory, controlled tools with human approval, a Slack integration, an initial Control Center, and experimental prototypes (see [Current Features](#current-features) and [Development Status](#development-status)). The target platform additionally introduces a dedicated Control Center, Slack integration, an explicit Reviewer stage, and a consolidated FastAPI backend — see the roadmap and target structure below.

## Current Features

> This section lists only functionality that is implemented and covered by tests. Anything else in this document is planned.

### Backend (`backend/`)

- Python package `koreai-backend` (`backend/pyproject.toml`, Python 3.11+), installable with `pip install -e ".[dev]"`.
- FastAPI application built by an app factory (`app.main:create_app`, instance `app.main:app`).
- `GET /health` liveness endpoint returning service name, version, environment and timestamp.
- Settings loaded from environment variables and an optional `.env` file (Pydantic Settings).
- Request middleware: gives each request an id (`X-Request-ID`, also in every log line), logs it and returns its duration in the `X-Process-Time-Ms` header.
- Package layout from the target structure (`api`, `core`, `agents`, `orchestration`, `knowledge`, `memory`, `tools`, `integrations`, `security`, `observability`).
- Smoke tests with `pytest` for the health endpoint, settings and package layout.
- Model provider abstraction (`app/core/llm/`): `LLMProvider` interface, Ollama and OpenAI (Chat Completions) adapters, model selection by `<provider>/<model>`, ordered fallback on outages, timeouts, rate limits and auth errors, per-call logging of model, latency and token counts, and provider-neutral tool calling (tool definitions, tool calls and tool results translated for both adapters). It is not exposed through an HTTP endpoint yet.

### Agent runtime (`backend/app/agents/`, `backend/app/orchestration/`)

- Agent execution interface: `Agent.run(AgentTask) -> AgentResult`, and `LLMAgent`, which completes a task with one LLM call through the model router.
- Built-in Researcher, Analyst, Developer and Creative agents. None executes code itself; code runs only through the sandbox tool, when granted (Phase 5, below). Each can use only the tools granted to it (Phase 4, below); agents without a grant have no tools and their prompts say so.
- Task planning: the Planner asks the LLM for a JSON plan (tasks, agents, dependencies), validates it (known agents, unique ids, no missing or circular dependencies, task limit) and asks once more if it is invalid.
- Orchestration engine: single-agent execution (one named agent, no planning) and multi-agent execution of a plan, where independent tasks run concurrently up to `MAX_PARALLEL_AGENTS`, each task gets the outputs of the tasks it depends on, and each task has a time limit.
- Execution state: runs and tasks move through checked status transitions (planning, running, reviewing, completed, failed, cancelled; pending, running, succeeded, failed, skipped) with timestamps, outputs, errors and token usage, kept in an in-memory store.
- Result verification: the Reviewer agent checks the final result against the objective and returns a structured verdict (approved, summary, issues).
- Guardian agent: rule-based policy and security checks, with no LLM call. It blocks objectives over a length limit or matching operator-defined patterns before any model is called, and drops task outputs that contain credentials or private keys (or blocked patterns) before they are passed to other agents, stored or returned.
- Browser agent: fetches the web pages named in its task (static HTML and plain text, no JavaScript) and extracts the requested data with the LLM. Off unless `BROWSER_ALLOWED_DOMAINS` lists domains; private and loopback addresses, other ports, non-text content, oversized pages and unchecked redirects are refused.
- HTTP access to runs (`POST /api/v1/runs`, `GET /api/v1/runs`, `GET /api/v1/runs/{id}`, `GET /api/v1/runs/{id}/trace`, `POST /api/v1/runs/{id}/cancel`, `POST /api/v1/runs/{id}/resume`): runs start in the background and are polled. **Off by default.** When enabled it requires an API key (Phase 5, below) and caps the runs in flight, overall and per tenant; every run spends LLM tokens.
- Tests mock the LLM, HTTP and DNS and make no network calls.

### Knowledge and memory (`backend/app/knowledge/`, `backend/app/memory/`)

- Document ingestion of PDFs: upload (`POST /api/v1/knowledge/documents`, raw PDF body with size limit), background processing with status (`processing`, `ready`, `failed` with the reason), list, read and delete. Other formats are not supported yet.
- PDF text extraction page by page (pypdf), with page and size limits. Password-protected PDFs are refused; scanned PDFs without a text layer fail with a clear reason (OCR is not implemented).
- Document chunking: chunks of `KNOWLEDGE_CHUNK_SIZE` characters with overlap, split at paragraph, line, sentence or word boundaries, never across pages.
- Embeddings in the model layer: `EmbeddingProvider` interface implemented by the Ollama (`/api/embed`) and OpenAI (`/embeddings`) adapters, `EMBEDDING_MODEL` selection and batching. No fallback between embedding models, because their vectors are not comparable.
- Qdrant integration over its REST API: one collection, cosine distance, a tenant index (`is_tenant`), batched upserts, filtered search and delete. Changing the embedding model never mixes vectors: searches filter on the model stored with each vector.
- RAG retrieval: `POST /api/v1/knowledge/search` returns the passages a query retrieves, and the Researcher agent searches the run's tenant's documents before answering.
- Document citations: agents cite passages as `[S1]`; each run returns the cited passages with document, page and excerpt (`run.citations`). Labels are kept consistent across all agents of a run, the Reviewer checks cited claims against the cited passages, and the Guardian also checks cited passages for credentials.
- Conversation memory: `/api/v1/conversations`; a run started with a `conversation_id` gives the planner and agents the conversation's recent messages, and a completed run adds its objective and result (with citations).
- Task memory: with `MEMORY_ENABLED`, runs, their tasks, outputs, citations and token usage are kept in SQLite and survive restarts; runs interrupted by a restart are marked failed.
- Tenant-aware knowledge isolation: every document, chunk, conversation and run belongs to the tenant named in `X-Tenant-ID`, and every read, search and delete is scoped to it (Qdrant filter, checked again on results, SQLite queries). Another tenant's data answers `404`. With `AUTH_MODE=api_keys` the tenant comes from the API key (Phase 5, below).
- Both are **off by default** (`MEMORY_ENABLED`, `KNOWLEDGE_ENABLED`) and use the runs API key. SQLite is the persistence layer (`SQLITE_PATH`).
- Tests mock LLMs and embeddings; an integration test runs against a real Qdrant in CI.

### Tools and integrations (`backend/app/tools/`, `backend/app/integrations/`)

- Controlled tool registry: every tool has a name (`<connector>.<operation>`), a description, a JSON Schema for its arguments (checked when configured) and an access level (`read` or `write`).
- Tool execution boundary: every call is checked for permission, validated against the schema, checked by the Guardian (credentials and blocked patterns in arguments, results and errors), run within a time limit and capped in size. At most `TOOL_MAX_CALLS_PER_TASK` calls per agent task. Agents call tools through native tool calling (OpenAI and Ollama), and each task records every call and its outcome.
- Tool permissions: a tools file grants tools to agents (`"analyst": ["crm.*"]`); agents without a grant have no tools, and grants that match nothing stop the backend at startup. The planner sees which agent has which tools.
- Approval flows: `write` tools need a human approval by default (overridable per tool). A held call is not run: it becomes an approval request (SQLite) that is approved or rejected through `/api/v1/approvals` or Slack buttons; approving runs the tool with the stored arguments after checking them again, once even if two people approve at once. Requests expire; runs never wait for a decision.
- REST API tools and business application connectors: each connector (a CRM, a document service, a developer tool or another business application) is declared in the tools file with its base URL, credentials read from an environment variable, and its operations. The model only fills arguments; path parameters are encoded, private addresses are refused unless allowed, credentials need https, redirects are not followed. No vendor-specific connector is built in.
- Slack integration: `slack.post_message` (approval by default) and `slack.read_messages` tools limited to allowed channels; mentioning the app in an allowed channel starts a run and posts the result in the thread; approval requests posted with Approve / Reject buttons that only listed approvers can press. Requests from Slack are checked against the signing secret. The Slack app manifest is in `integrations/slack/`.
- `GET /api/v1/tools` lists tools, schemas, approval rules and which agents may call them.
- **Off by default** (`TOOLS_ENABLED`, `SLACK_*`); needs the runs API and uses its key.
- Tests use fake tools, mocked HTTP for connectors and the Slack Web API, a fake DNS resolver and scripted LLMs; no test calls Slack, a connector or a model.

### Security and observability (`backend/app/security/`, `backend/app/observability/`)

- Authentication: with `AUTH_MODE=api_keys`, every API key belongs to one tenant, which the requests made with it act for (`X-API-Key` or `Authorization: Bearer`); a header naming another tenant is refused with `403`. Keys are stored hashed, can expire and be revoked, and are managed with `python -m app.security keys create|list|revoke`. The default `shared_key` mode (one `RUNS_API_KEY`, tenant named by the caller) is refused with `ENVIRONMENT=production`.
- Role-based access control: every key has a role, `viewer` (reads runs, conversations, documents and tools), `member` (also starts, cancels and resumes runs and changes conversations and documents; the default), `approver` (also decides tool approvals) or `admin` (also reads the audit log and usage and cost). Every API route requires a permission; a refusal answers `403` and is audited. Keys made before roles existed, and the shared key, are `admin`.
- Tenant-level agent and tool permissions: an optional JSON file (`TENANT_PERMISSIONS_PATH`) lists the agents and tools each tenant's runs may use. The planner only sees the tenant's agents, runs naming another agent are refused, and tools outside the tenant's list are refused and hidden from the model. It narrows the per-agent grants of the tools file and never widens them; the file is checked at startup.
- Tenant isolation: runs, traces, conversations, documents, approvals and audit events are scoped to the authenticated tenant; tools can belong to a tenant (the Slack tools belong to `SLACK_TENANT_ID`) and are refused to, and hidden from, runs of other tenants; Slack approval buttons only show and decide that tenant's requests; `RUNS_MAX_ACTIVE_PER_TENANT` caps one tenant's runs in flight.
- Secret management: every secret can be read from a file (`<NAME>_FILE`, for Docker or Kubernetes secrets); known secrets and anything that looks like a credential are redacted from logs; a tools file containing a credential is refused; the sandbox gets none of the backend's environment.
- Execution boundaries: a time limit for a whole run (`RUN_TIMEOUT_SECONDS`) and a token budget (`RUN_MAX_TOKENS`), on top of the task and tool limits; each limit hit is logged, counted and audited.
- Failure recovery and execution controls: a task whose model providers were all unavailable or rate limited is retried (`AGENT_TASK_RETRIES`, with a growing wait), never once it has run a tool or asked for an approval; a run in progress can be cancelled (`POST /api/v1/runs/{id}/cancel`, it ends `cancelled`); a failed or cancelled run can be resumed (`POST /api/v1/runs/{id}/resume`): a new run with the same plan reuses the tasks that succeeded and runs the others again. Cancels and resumes are audited.
- Token consumption and cost tracking: every model call (planning, tasks, review, embeddings) is recorded with its tenant, run and task, tokens and cost, priced from `LLM_PRICES` (per million tokens, per model or provider). Each run shows its cost (`run.cost`), `GET /api/v1/usage` sums a tenant's usage by model, day or run, and `/metrics` counts cost per model. Calls of models without a price are counted as unpriced; there are no built-in prices.
- Audit logging: an append-only log in SQLite (and as JSON log lines) of refused requests, runs created, limits hit, tool calls, approval decisions, document and conversation changes and API key changes, with actor, tenant, outcome and request id, readable per tenant at `GET /api/v1/audit`. Objectives, tool arguments, results and document text are not stored there.
- Execution traces and metrics: every run records a trace (planning, tasks, each LLM call with provider, model, attempt and tokens, tool calls, document searches, review) at `GET /api/v1/runs/{id}/trace`; with `METRICS_ENABLED`, `GET /metrics` serves Prometheus metrics (requests, runs, tasks, LLM calls and tokens, tool calls, authentication failures, Guardian blocks, limits hit), protected by its own token.
- Isolated code execution: the `sandbox.run_python` tool runs code written by an agent in a throwaway gVisor (`runsc`) container with no network, a read-only file system, no capabilities and memory, CPU, process and time limits. Agents need a grant to use it, and the host needs Docker with gVisor.
- Tests use fake clocks, a fake Docker process, SQLite in memory and scripted LLMs; no test needs Docker or calls a model. End-to-end tests run the real server under uvicorn with the production wiring, keys created with the CLI, a fake Ollama server and a fake CRM over HTTP (planning, tool call, approval, cost, trace, audit, retry, cancel and resume).

### Enterprise infrastructure (Phase 6)

- Provider routing: Anthropic (Messages API) and Google (Gemini `generateContent`) adapters next to Ollama and OpenAI, all with tool calling translated to each API (Gemini's thought signatures are carried across turns). A hosted provider is used only when its key is set. `MODEL_ROUTES` gives the planner, the reviewer, the browser and each specialist agent its own model chain; routes not listed use `DEFAULT_MODEL` and `FALLBACK_MODEL`, and an unknown route or provider stops the backend at startup.
- Model fallback: every call tries its chain in order on outages, timeouts, rate limits, authentication errors and empty answers; a refusal for the request's content is not retried elsewhere. A circuit breaker per model skips a model after `LLM_CIRCUIT_FAILURES` consecutive failures for `LLM_CIRCUIT_COOLDOWN_SECONDS`, then lets one request through to test it. Breaker changes are logged, skipped models appear in run traces, and both are counted in `/metrics`.
- Distributed caching: `CACHE_BACKEND=redis` (shared by every backend process) or `memory`. Embeddings are cached per text (`EMBEDDING_CACHE_TTL_SECONDS`, 7 days); chat answers only when `LLM_CACHE_TTL_SECONDS` is above 0, and only complete text answers (no tool calls, no answers cut by a token limit); a plan or review verdict that is not valid is dropped from the cache, so it is never replayed, and an answer the Guardian would block is never stored. Keys hash the tenant with the whole request (messages, tools, model chain, parameters), so tenants never share entries. A cache that fails or is slower than `CACHE_TIMEOUT_SECONDS` counts as a miss; hits, misses, stores and errors are counted in `/metrics`. A cache hit makes no model call and records no usage.
- Reliability: `GET /ready` reports readiness separately from `/health` (database required; cache and Qdrant optional, reported as `degraded`; `starting` and `draining` answer 503). From the shutdown signal on, the backend refuses new runs and document uploads (503 over HTTP, the busy reply in Slack) and gives runs and ingestion in progress `SHUTDOWN_GRACE_SECONDS` to finish; the image limits uvicorn's wait for open HTTP requests to 10 seconds, so the drain always starts.
- Backups: `python -m app.core.backup DEST` copies the SQLite database while the backend runs (SQLite online backup, checked with `PRAGMA integrity_check` before it is published under its name; it never replaces a file and a failed backup leaves none).
- Enterprise deployment workflows: a release workflow (`.github/workflows/release.yml`) that, for a `vX.Y.Z` tag, runs the whole CI and publishes versioned backend and Control Center images to GHCR with an SBOM and build provenance; a production Compose stack (`infrastructure/compose/docker-compose.prod.yml`) with the released images, secrets in files, Redis behind a password, Qdrant behind an API key, a read-only backend filesystem, ports on `127.0.0.1` only, log rotation and startup gated on `/ready`; and a runbook for releasing, deploying, upgrading, rolling back, backing up and restoring: [docs/deployment.md](docs/deployment.md).
- Go gateway evaluation: the Go prototype was built, measured and reviewed; it is not adopted for now, and its useful ideas (breaker, Redis cache) were brought into the backend with its defects fixed. See [docs/go-gateway-evaluation.md](docs/go-gateway-evaluation.md).
- Scaling limit: one backend process per SQLite database, because run state, cancellation and recovery live in the process. Several replicas need PostgreSQL persistence, which is planned.
- Tests mock every provider API over HTTP (no test calls Anthropic, Google, OpenAI or Ollama); a Redis integration test runs against a real Redis in CI, and CI smoke-tests the production stack with the images it builds (readiness, credentials on Redis and Qdrant, operator commands on the read-only filesystem, graceful stop).

### Control Center (`frontend/`)

- Next.js + React + TypeScript + TailwindCSS app.
- Overview page that polls the backend health and shows Healthy, Degraded or Unreachable, with version, environment and latency.
- Server-side `/api/health` route that calls the backend, so the browser never calls it directly.
- The earlier experimental dashboard is kept at `/dashboard` with simulated data; it is not connected to the backend.
- Tests with Vitest and Testing Library.

### Infrastructure and CI

- Dockerfiles for the backend and the Control Center (non-root, with health checks).
- Docker Compose stack in `infrastructure/compose/`: backend (with a volume for its SQLite data and a read-only `config/` folder for the tools file), Control Center, Qdrant, Redis (cache), Postgres, and Ollama as an opt-in profile. A separate production stack, `docker-compose.prod.yml` (Phase 6, above).
- GitHub Actions workflows: `ci.yml` runs backend lint (ruff) and tests (pytest, Python 3.11 and 3.12, with real Qdrant and Redis for the integration tests), frontend lint, typecheck, tests and build, compose validation and image builds, a smoke test of the development stack (`infrastructure/compose/smoke-test.sh`: the backend container starts, keys are created with the CLI, and health, readiness, authentication and roles are checked over HTTP) and one of the production stack (`infrastructure/compose/prod-smoke-test.sh`). `release.yml` publishes images for version tags.

### Not implemented yet

User accounts and single sign-on, custom roles (the four roles are fixed), budgets or limits on cost, JavaScript rendering in the Browser agent, document formats other than PDF, OCR, Graph RAG, episodic memory, database tools, vendor-specific connectors, the marketplace, third-party agent integrations, request rate limiting, the API gateway, the WebSocket interface, PostgreSQL persistence and running several backend replicas are **planned**, not implemented. See the [Roadmap](#roadmap).

## Tech Stack

| Layer | Technology | Purpose |
|---|---|---|
| Orchestrator | Python 3.11+, asyncio | Agent coordination and task execution |
| Agent Framework | LangChain, Pydantic | Agent structure and data validation |
| API Gateway | Node.js 20+, TypeScript | API access and request management |
| Web UI | Next.js, React, TailwindCSS | User interface |
| Short-term Memory | Redis | Conversation state and messaging |
| Vector Database | Qdrant | Semantic document retrieval |
| Relational Database | PostgreSQL | Users, logs, and billing data |
| Code Isolation | gVisor | Isolated code execution environment |
| Infrastructure | Docker, Docker Compose | Reproducible deployment |

> This table describes the target stack. In use today: Python 3.11+, FastAPI, Pydantic, pypdf, jsonschema and pytest in `backend/`, Qdrant for document vectors, SQLite as the initial persistence layer, Redis as a cache for model answers and embeddings (not for conversation state, which is in SQLite), Ollama, OpenAI, Anthropic or Google for models (Ollama or OpenAI for embeddings), Next.js for the Control Center, and Docker Compose with GitHub Actions for deployment. Everything else is planned or exists only in prototypes. Technology choices will evolve as implementation and performance requirements become clearer. Planned additions include PostgreSQL persistence; the optional Go gateway was evaluated in Phase 6 and is not adopted for now ([docs/go-gateway-evaluation.md](docs/go-gateway-evaluation.md)).

## Initial Use Case: Document Intelligence

The first practical application used to validate the platform is intelligent document processing. One example is a public procurement document analyzer.

A user uploads a procurement notice and asks KoreAI to:

- Identify mandatory documentation.
- Extract eligibility requirements.
- Find submission deadlines.
- Analyze financial and technical requirements.
- Identify potential risks.
- Generate a structured report.
- Provide references to the original document pages.

This initial use case provides a concrete environment for developing and testing orchestration, document retrieval, agent collaboration, and verification. It does not limit KoreAI to procurement or document analysis.

## Quick Start

What runs today: the FastAPI backend (`/health`, and when enabled the agent runtime, document knowledge, memory, tools and approvals APIs, and the Slack integration) and the Control Center, a status page that shows the backend health. The fastest way to start both is Docker Compose; you can also run each part by hand.

### Prerequisites

- Docker with Docker Compose, for the full stack.
- Python 3.11 or newer and Node.js 20 or newer, to run the parts by hand.

### 1. Clone the repository

```bash
git clone https://github.com/kauand3v/KoreAI.git
cd KoreAI
```

### 2. Option A: start the full stack with Docker Compose

```bash
cp infrastructure/compose/.env.example infrastructure/compose/.env   # optional overrides
docker compose -f infrastructure/compose/docker-compose.yml up -d --build
docker compose -f infrastructure/compose/docker-compose.yml ps
```

| Service | URL |
|---|---|
| Control Center | <http://localhost:3000> |
| Backend | <http://localhost:8000/health>, docs at <http://localhost:8000/docs> |
| Qdrant | <http://localhost:6333> (used by the backend when `KNOWLEDGE_ENABLED=true`) |
| Redis | `localhost:6379` (cache for embeddings, and for chat answers when `LLM_CACHE_TTL_SECONDS` is set) |
| Postgres | `localhost:5432` (started, not used by the backend yet) |

To run local models, add the Ollama service with `--profile ollama` and pull a model:

```bash
docker compose -f infrastructure/compose/docker-compose.yml --profile ollama up -d
docker compose -f infrastructure/compose/docker-compose.yml exec ollama ollama pull llama3.1
```

Stop with `down`, or `down -v` to also delete the volumes. See [`infrastructure/README.md`](infrastructure/README.md). To run KoreAI on a server, use the production stack instead: [docs/deployment.md](docs/deployment.md).

### 3. Option B: install and start the backend by hand

```bash
cd backend
python -m venv .venv
```

Activate the environment.

Linux and macOS:

```bash
source .venv/bin/activate
```

Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

Install and run:

```bash
pip install -e ".[dev]"
uvicorn app.main:app --reload --port 8000
```

Check that it is up:

```bash
curl http://localhost:8000/health
```

```json
{"status": "ok", "service": "koreai-backend", "version": "0.1.0", "environment": "development", "timestamp": "..."}
```

Interactive API docs are served at <http://localhost:8000/docs>.

Then, in another terminal, start the Control Center:

```bash
cd frontend
npm ci
npm run dev        # http://localhost:3000, reads the backend from API_URL (default http://localhost:8000)
```

### 4. Run the tests

Backend, from `backend/`:

```bash
pytest
ruff check .
ruff format --check .
```

Frontend, from `frontend/`:

```bash
npm run lint
npm run typecheck
npm test
npm run build
```

The same checks run in CI on every pull request and on pushes to `main` (`.github/workflows/ci.yml`), together with a validation of the compose file and a build of both Docker images.

See [`backend/README.md`](backend/README.md) and [`frontend/README.md`](frontend/README.md) for details.

### 5. Optional: ask questions about a PDF

With the compose stack and the `ollama` profile running, pull a chat model and the embedding model, then enable the runs API, memory and knowledge in `infrastructure/compose/.env` (`RUNS_API_ENABLED=true`, `RUNS_API_KEY=<32+ characters>`, `MEMORY_ENABLED=true`, `KNOWLEDGE_ENABLED=true`) and restart the backend:

```bash
docker compose -f infrastructure/compose/docker-compose.yml exec ollama ollama pull llama3.1
docker compose -f infrastructure/compose/docker-compose.yml exec ollama ollama pull nomic-embed-text

H=(-H "X-API-Key: $RUNS_API_KEY" -H "X-Tenant-ID: acme")
curl -X POST "localhost:8000/api/v1/knowledge/documents?filename=notice.pdf" "${H[@]}" \
  -H "Content-Type: application/pdf" --data-binary @notice.pdf        # 202, poll until "ready"
curl -X POST localhost:8000/api/v1/runs "${H[@]}" -H 'content-type: application/json' \
  -d '{"objective": "What is the submission deadline?"}'             # poll GET /api/v1/runs/<id>
```

The finished run's `output` cites passages as `[S1]`, and `citations` gives the document, page and text of each. See [`backend/README.md`](backend/README.md#knowledge-and-memory-appknowledge-appmemory) for conversations and the other endpoints.

### 6. Optional: let agents use tools, with approval

Declare your connectors and grants, set their secrets, and enable tools (`TOOLS_ENABLED=true`, with the runs API on):

```bash
cp backend/tools.example.json infrastructure/compose/config/tools.json        # edit: base URL, operations, grants
cp infrastructure/compose/connectors.env.example infrastructure/compose/connectors.env   # CRM_API_TOKEN=...

curl localhost:8000/api/v1/tools -H "X-API-Key: $RUNS_API_KEY"                 # what agents can call
curl -X POST localhost:8000/api/v1/runs "${H[@]}" -H 'content-type: application/json' \
  -d '{"objective": "Add a note to the Acme contact: proposal sent today"}'
curl "localhost:8000/api/v1/approvals?status=pending" "${H[@]}"                 # the held write
curl -X POST localhost:8000/api/v1/approvals/<id>/approve "${H[@]}"              # runs it now
```

For Slack (mentions, Slack tools, approval buttons), see [`integrations/slack/README.md`](integrations/slack/README.md).

### 7. Optional: per-tenant API keys, audit log and metrics

For anything beyond local development, give each tenant its own key instead of the shared one: set `AUTH_MODE=api_keys` and create keys from the backend (the key is printed once):

```bash
docker compose -f infrastructure/compose/docker-compose.yml exec backend \
  python -m app.security keys create --tenant acme --name "crm sync" --role member --expires-in-days 90

H=(-H "X-API-Key: <the key>")                                   # the tenant comes from the key
curl "localhost:8000/api/v1/audit?limit=20" "${H[@]}"           # who did what, for this tenant
curl localhost:8000/api/v1/runs/<id>/trace "${H[@]}"             # spans of a run
curl -X POST localhost:8000/api/v1/runs/<id>/cancel "${H[@]}"     # stop a run in progress
curl -X POST localhost:8000/api/v1/runs/<id>/resume "${H[@]}"     # retry a failed or cancelled run
curl "localhost:8000/api/v1/usage?group_by=day" "${H[@]}"         # tokens and cost (admin keys)
```

Roles are `viewer`, `member` (default), `approver` (decides approvals) and `admin` (audit log, usage). To limit the agents and tools of each tenant, copy `backend/tenants.example.json` to `infrastructure/compose/config/tenants.json` and set `TENANT_PERMISSIONS_PATH=/config/tenants.json`; to track cost, set `LLM_PRICES` (see `.env.example`).

With `METRICS_ENABLED=true` and `METRICS_TOKEN`, Prometheus scrapes `GET /metrics` with `Authorization: Bearer <METRICS_TOKEN>`. See [`backend/README.md`](backend/README.md#security-and-observability-appsecurity-appobservability) for the code sandbox and the other settings.

## Environment Variables

Used by the backend today:

| Variable | Purpose | Default |
|---|---|---|
| `ENVIRONMENT` | `development`, `test` or `production` | `development` |
| `LOG_LEVEL` | Python log level | `INFO` |
| `APP_NAME` | Title shown in the OpenAPI docs | `KoreAI` |
| `SERVICE_NAME` | `service` field of `/health` | `koreai-backend` |
| `DEFAULT_MODEL` | Primary model, as `<provider>/<model>` | `ollama/llama3.1` |
| `FALLBACK_MODEL` | Fallback models, comma-separated, tried in order | None |
| `OPENAI_API_KEY` | Enables the `openai` provider | None |
| `OPENAI_BASE_URL` | OpenAI or OpenAI-compatible endpoint | `https://api.openai.com/v1` |
| `OLLAMA_BASE_URL` | Ollama server | `http://localhost:11434` |
| `LLM_TIMEOUT_SECONDS` | Per-request timeout for every provider | `60` |
| `SHUTDOWN_GRACE_SECONDS` | On shutdown, how long runs and document ingestion in progress may take to finish (Phase 6) | `20` |

Agent runtime (read when the runs API is enabled, or by code that calls the `from_env` helpers):

| Variable | Purpose | Default |
|---|---|---|
| `MAX_PARALLEL_AGENTS` | Tasks that may run at the same time | `5` |
| `MAX_PLAN_TASKS` | Most tasks a plan may contain | `8` |
| `AGENT_TASK_TIMEOUT_SECONDS` | Time limit for one task | `120` |
| `REVIEW_RESULTS` | Run the Reviewer on each result | `true` |
| `GUARDIAN_MAX_OBJECTIVE_CHARS` | Longest objective the Guardian accepts | `20000` |
| `GUARDIAN_BLOCKED_PATTERNS` | JSON list of regular expressions to block in objectives and outputs | none |
| `GUARDIAN_DETECT_SECRETS` | Block outputs that contain credentials or private keys | `true` |
| `BROWSER_ALLOWED_DOMAINS` | Comma-separated domains the Browser agent may fetch; empty keeps it off | none |
| `BROWSER_MAX_PAGES` / `BROWSER_MAX_BYTES` / `BROWSER_TIMEOUT_SECONDS` | Browser limits per task / page / request | `3` / `1000000` / `15` |
| `RUNS_API_ENABLED` | Mount `/api/v1/runs` | `false` |
| `RUNS_API_KEY` | Shared key for `X-API-Key`, at least 32 characters; required when enabled | none |
| `RUNS_API_MAX_ACTIVE` | Most runs in flight through the API | `10` |

Knowledge and memory (Phase 3; both need `RUNS_API_ENABLED` and use its key):

| Variable | Purpose | Default |
|---|---|---|
| `MEMORY_ENABLED` | Conversations API and runs kept in SQLite (task memory) | `false` |
| `KNOWLEDGE_ENABLED` | Documents and search API, document retrieval for the Researcher | `false` |
| `SQLITE_PATH` | SQLite file for documents registry, conversations and runs | `data/koreai.db` |
| `MEMORY_HISTORY_MESSAGES` / `MEMORY_HISTORY_MAX_CHARS` | Conversation messages given to a run / their character budget | `10` / `12000` |
| `QDRANT_URL` | Qdrant connection | `http://localhost:6333` |
| `QDRANT_API_KEY` | Qdrant API key, if the server requires one | none |
| `QDRANT_COLLECTION` | Collection shared by all tenants | `koreai_chunks` |
| `EMBEDDING_MODEL` | Embedding model, as `<provider>/<model>` | `ollama/nomic-embed-text` |
| `EMBEDDING_BATCH_SIZE` | Texts per embedding request | `32` |
| `KNOWLEDGE_CHUNK_SIZE` / `KNOWLEDGE_CHUNK_OVERLAP` | Chunk length / overlap, in characters | `1000` / `150` |
| `KNOWLEDGE_MAX_UPLOAD_BYTES` / `KNOWLEDGE_MAX_PAGES` / `KNOWLEDGE_MAX_CHUNKS` | Limits per document | `20971520` / `500` / `5000` |
| `KNOWLEDGE_MAX_ACTIVE_INGESTIONS` | Documents processed at the same time | `2` |
| `KNOWLEDGE_TOP_K` / `KNOWLEDGE_MIN_SCORE` | Passages retrieved per query / lowest score kept | `5` / none |

Tools and integrations (Phase 4; tools need `RUNS_API_ENABLED` and use its key):

| Variable | Purpose | Default |
|---|---|---|
| `TOOLS_ENABLED` | Tools for agents, `/api/v1/tools` and `/api/v1/approvals` | `false` |
| `TOOLS_CONFIG_PATH` | Tools file: connectors, per-agent permissions, approval overrides | `tools.json` |
| `TOOL_TIMEOUT_SECONDS` / `TOOL_MAX_CALLS_PER_TASK` / `TOOL_MAX_RESULT_CHARS` | Limits per call / per task / per result | `30` / `5` / `8000` |
| `TOOL_APPROVAL_TTL_SECONDS` | How long an approval request stays open | `86400` |
| *(named in the tools file)* | Credentials of each REST connector, e.g. `CRM_API_TOKEN` | none |
| `SLACK_BOT_TOKEN` / `SLACK_SIGNING_SECRET` | Slack app bot token (`xoxb-`) / signing secret | none |
| `SLACK_ALLOWED_CHANNELS` | Channel ids (optionally `id:name`) the app may read, post to and answer in | none |
| `SLACK_EVENTS_ENABLED` / `SLACK_TENANT_ID` | Mentions start runs / tenant of those runs | `false` / none |
| `SLACK_APPROVALS_CHANNEL` / `SLACK_APPROVER_IDS` | Approval requests with buttons / Slack users who may decide | none |
| `SLACK_TIMEOUT_SECONDS` | Per-request timeout to the Slack Web API | `10` |

Security and observability (Phase 5):

| Variable | Purpose | Default |
|---|---|---|
| `AUTH_MODE` | `shared_key` (one `RUNS_API_KEY`, tenant named by the caller; refused in production) or `api_keys` (per-tenant keys with roles) | `shared_key` |
| `TENANT_PERMISSIONS_PATH` | JSON file with the agents and tools each tenant may use | none (everything allowed) |
| `LLM_PRICES` / `LLM_PRICE_CURRENCY` | Prices per million tokens by model (`{"openai/gpt-4o-mini": {"input": 0.15, "output": 0.6}}`, `provider/*` allowed) / their currency | none / `USD` |
| `AGENT_TASK_RETRIES` / `AGENT_TASK_RETRY_BACKOFF_SECONDS` | Extra attempts for a task after a provider outage or rate limit / wait before the first, doubled after | `1` / `2` |
| `RUNS_MAX_ACTIVE_PER_TENANT` | Most runs in flight for one tenant | none |
| `RUN_TIMEOUT_SECONDS` / `RUN_MAX_TOKENS` | Time limit / token budget of a whole run | `600` / none |
| `TRACE_MAX_SPANS` | Most trace spans kept per run | `500` |
| `METRICS_ENABLED` / `METRICS_TOKEN` | Serve `GET /metrics` / its bearer token, at least 32 characters | `false` / none |
| `SANDBOX_ENABLED` | Offer the `sandbox.run_python` tool (agents still need a grant) | `true` |
| `SANDBOX_RUNTIME` / `SANDBOX_IMAGE` | Container runtime / image of the sandbox | `runsc` / `python:3.12-slim` |
| `SANDBOX_TIMEOUT_SECONDS` / `SANDBOX_MEMORY_MB` / `SANDBOX_CPUS` / `SANDBOX_PIDS_LIMIT` | Limits per sandbox run | `10` / `256` / `1` / `64` |
| `<NAME>_FILE` | Read the secret `<NAME>` (`RUNS_API_KEY`, `METRICS_TOKEN`, `OPENAI_API_KEY`, `QDRANT_API_KEY`, `SLACK_BOT_TOKEN`, `SLACK_SIGNING_SECRET`, connector credentials) from this file | none |

Enterprise infrastructure (Phase 6):

| Variable | Purpose | Default |
|---|---|---|
| `ANTHROPIC_API_KEY` | Enables the `anthropic` provider | none |
| `ANTHROPIC_BASE_URL` / `ANTHROPIC_MAX_TOKENS` | Anthropic endpoint / most tokens per answer (the API requires a cap) | `https://api.anthropic.com/v1` / `4096` |
| `GOOGLE_API_KEY` | Enables the `google` provider (Gemini API) | none |
| `GOOGLE_BASE_URL` | Gemini API endpoint | `https://generativelanguage.googleapis.com/v1beta` |
| `MODEL_ROUTES` | Per-agent model chains, JSON: route (`planner`, `reviewer`, `browser`, `researcher`, `analyst`, `developer`, `creative`) to a model or a list of models, primary first | none |
| `LLM_CIRCUIT_FAILURES` / `LLM_CIRCUIT_COOLDOWN_SECONDS` | Consecutive failures that open a model's circuit (0 turns breakers off) / how long it stays open | `5` / `30` |
| `CACHE_BACKEND` | `none`, `memory` (one process) or `redis` | `none` |
| `REDIS_URL` | Redis connection (`redis://`, `rediss://` or `unix://`); required with `CACHE_BACKEND=redis` | none |
| `CACHE_KEY_PREFIX` / `CACHE_TIMEOUT_SECONDS` / `CACHE_MEMORY_MAX_ENTRIES` | Prefix of every key / most time a cache operation may take / entries kept by the memory backend | `koreai` / `0.5` / `10000` |
| `LLM_CACHE_TTL_SECONDS` / `EMBEDDING_CACHE_TTL_SECONDS` | How long chat answers (0: not cached) / embeddings are reused | `0` / `604800` |

The secrets `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY` and `REDIS_URL` can also be read from `<NAME>_FILE`.

Used by the Control Center (`frontend/`):

| Variable | Purpose | Default |
|---|---|---|
| `API_URL` | Backend base URL, read by the Next.js server at runtime | `http://localhost:8000` |

Planned (not read by any code yet):

| Variable | Purpose | Default |
|---|---|---|
| `DATABASE_URL` | Database connection | Local development configuration |

**Security note:** development credentials and default database passwords must never be reused in production. Configure secrets, database access, network restrictions, and sandbox isolation according to the deployment environment.

## Roadmap

KoreAI is being developed incrementally. The following capabilities are planned and should not be considered implemented until merged and tested.

### Phase 1 — Foundation

- [ ] Consolidate repository architecture.
- [x] Establish Python packaging and backend structure.
- [x] Implement FastAPI application (app factory and `/health`).
- [x] Implement model provider abstraction (base interface, Ollama and OpenAI adapters, model selection and fallback).
- [x] Establish automated testing and CI (pytest, vitest, ruff, ESLint, GitHub Actions).
- [x] Create the initial Control Center (status overview of the backend health).

### Phase 2 — Agent Runtime

- [x] Implement the agent execution interface.
- [x] Implement task planning.
- [x] Implement the orchestration engine.
- [x] Implement single-agent execution.
- [x] Implement multi-agent task coordination.
- [x] Add execution state management.
- [x] Implement result verification.
- [x] Browser agent for dynamic data extraction (static pages from allowed domains; no JavaScript rendering yet).
- [x] Reviewer agent for response validation.
- [x] Guardian agent for policy and security checks.

### Phase 3 — Knowledge and Memory

- [x] Implement document ingestion (PDF).
- [x] Implement PDF text extraction (text layer; no OCR).
- [x] Implement document chunking.
- [x] Integrate Qdrant.
- [x] Implement RAG retrieval.
- [x] Add document citations (document, page and excerpt; checked by the Reviewer).
- [x] Implement conversation and task memory (SQLite).
- [x] Add tenant-aware knowledge isolation (data scoped by tenant; tenants are not yet bound to authenticated users).
- [ ] Graph RAG and relationship-aware retrieval.
- [ ] Episodic memory for long-term contextual recall.

### Phase 4 — Tools and Integrations

- [x] Implement a controlled tool registry (JSON Schema inputs, access levels, execution limits, Guardian checks).
- [x] Implement REST API tools.
- [x] Develop Slack integration (tools, mentions as an entry point, approval buttons).
- [x] Add external business application connectors (declared REST connectors; no vendor-specific connectors yet).
- [x] Implement tool permissions and approval flows (per-agent grants; approvals through the API or Slack).
- [ ] Marketplace for custom agents and tools.
- [ ] Third-party agent integrations.

### Phase 5 — Security and Observability

- [x] Implement authentication and authorization (per-tenant API keys with roles).
- [x] Implement tenant isolation.
- [x] Add secure secret management (secret files, log redaction).
- [x] Add execution boundaries (run time limit and token budget, per-tenant run cap).
- [x] Implement audit logging.
- [x] Add execution traces and metrics.
- [x] Introduce isolated code execution where needed (gVisor sandbox tool).
- [x] Role-based access control (RBAC: viewer, member, approver, admin).
- [x] Tenant-level tool and agent permissions.
- [x] Token consumption and cost tracking (per call, run and tenant; prices from configuration).
- [x] Expanded automated and end-to-end testing (real server with fake model and CRM; compose smoke test in CI).
- [x] Improved failure recovery and execution controls (task retries, cancel and resume runs).

### Phase 6 — Enterprise Infrastructure

- [x] Expand provider routing (Anthropic and Google adapters, per-agent model routes).
- [x] Implement model fallback (per-call model chains with a circuit breaker per model).
- [x] Introduce distributed caching (Redis or in-memory cache for model answers and embeddings, per tenant).
- [x] Evaluate the Go gateway (measured and reviewed; not adopted for now, see `docs/go-gateway-evaluation.md`).
- [x] Improve scalability and reliability (readiness endpoint, graceful shutdown, online SQLite backups).
- [x] Prepare enterprise deployment workflows (release images on GHCR, production Compose stack, deployment runbook).

### Phase 7 — Multimodal Capabilities

- [ ] Voice input and output.
- [ ] Image and document understanding.
- [ ] Multimodal agent workflows.

## Project Structure

The current repository organization:

```text
KoreAI/
├── backend/            # FastAPI backend (LLM layer, agent runtime, knowledge, memory, tools, security; see backend/README.md)
│   ├── app/            # api, core, agents, orchestration, knowledge, memory, tools, integrations, security, observability
│   ├── tests/          # pytest (LLMs, embeddings, HTTP, Slack and Docker mocked; Qdrant and Redis integration tests)
│   ├── tools.example.json  # example tools file (connectors, permissions)
│   └── pyproject.toml
├── frontend/           # Control Center (Next.js); /dashboard keeps the earlier prototype
├── integrations/
│   └── slack/          # Slack app manifest and setup (the code is in backend/app/integrations/slack)
├── infrastructure/
│   └── compose/        # docker-compose.yml (development: backend, frontend, Qdrant, Redis, Postgres, optional Ollama),
│                       # docker-compose.prod.yml (production), smoke tests, config/ for tools.json, secrets/ (not committed)
├── docs/               # deployment.md (runbook), go-gateway-evaluation.md
├── prototypes/         # Experimental prototypes, not wired into the backend
│   ├── kore-ai/        # proxy, .kore policy parser, Go proxy, Guardian security modules
│   └── docker/         # early Docker/Redis files
├── .github/
│   └── workflows/      # ci.yml: lint, tests, builds, smoke tests; release.yml: images on GHCR
├── .gitignore
└── README.md
```

The intended target organization, to be introduced progressively as existing experimental components are consolidated:

```text
KoreAI/
├── backend/
│   ├── app/
│   │   ├── api/
│   │   ├── core/
│   │   ├── agents/
│   │   ├── orchestration/
│   │   ├── knowledge/
│   │   ├── memory/
│   │   ├── tools/
│   │   ├── integrations/
│   │   ├── security/
│   │   └── observability/
│   ├── tests/
│   └── pyproject.toml
│
├── frontend/
│   ├── src/
│   │   ├── app/
│   │   ├── components/
│   │   ├── features/
│   │   ├── hooks/
│   │   └── lib/
│   └── package.json
│
├── gateway/
│   └── go/
│
├── integrations/
│   └── slack/
│
├── infrastructure/
│   ├── docker/
│   └── compose/
│
├── docs/
├── scripts/
├── .github/
│   └── workflows/
│
├── .gitignore
├── LICENSE
└── README.md
```

The internal structure may evolve as the project develops.

## Development Status

KoreAI is currently in pre-alpha development. The target architecture described in this document is not yet fully implemented or integrated.

**Consolidated so far:** the `backend/` package is the foundation that new Python code builds on. From the prototypes, the request timing middleware of the `kore-ai/proxy` prototype was migrated to `backend/app/observability/`.

**Prototypes (`prototypes/`):** the earlier `prototypes/kore-ai/` and `docker/` folders were moved there unchanged. They are kept for reference and are not imported by the backend. Their state as of this consolidation:

| Prototype | State | Plan |
|---|---|---|
| `prototypes/kore-ai/proxy/` (FastAPI) | Runs; health endpoint and request logging superseded by `backend/`. | Tenant header check superseded by the backend's authentication (Phase 5); kept for reference only. |
| `prototypes/kore-ai/kore-ai/security/*.py` | Tenant registry and Guardian policy validator, self-contained. | Not migrated: `backend/app/security/` was built from the spec in Phase 5; kept for reference only. |
| `prototypes/kore-ai/kore-ai/kore-ai/parser/` | `.kore` route-policy lexer/parser; `lexer.py` has indentation errors and does not import. | Not in the KoreAI.txt roadmap; kept for reference only. |
| `prototypes/kore-ai/kore-ai/engine.py`, `interface/` | Import modules that do not exist (`kore_ai.*`, `engine.*`). | Not runnable; kept for reference only. |
| `prototypes/kore-ai/**/*.go` | Go proxy, cache, circuit breaker, security middleware; builds, no tests. | Evaluated in Phase 6 and not adopted for now ([docs/go-gateway-evaluation.md](docs/go-gateway-evaluation.md)); kept for reference only. |
| `prototypes/kore-ai/tests/test.py` | Imports a missing `engine` package; does not run. | Superseded by `backend/tests/`. |
| `prototypes/docker/` | `redis.conf` contains Compose YAML; `grafana-dashboard.json` is an editor error dump. | Superseded by `infrastructure/compose/` (Redis is configured there since Phase 6); kept for reference only. |

The immediate engineering priority is to consolidate the existing codebase, establish a reliable core, and deliver a working end-to-end agent workflow. Features described as planned or targeted must not be interpreted as production-ready functionality.

## Security Considerations

KoreAI handles model-generated outputs, external tools, documents, and potentially untrusted code. These capabilities require careful security controls.

Before using the platform with sensitive data or production workloads, validate:

- Tenant authorization and data isolation across all services.
- Sandbox isolation, network access restrictions, and resource limits.
- Tool permissions and execution boundaries.
- Secret management and API authentication.
- Input validation and protection against prompt injection.
- Logging policies that avoid exposing credentials or private documents.
- Human approval policies for sensitive operations.
- Audit logging and execution boundaries.

Sandbox time limits alone are not a complete security boundary. The isolation environment and its configuration must be independently validated.

## Engineering Principles

KoreAI is being developed around the following principles:

1. **Execution over conversation:** AI should help complete objectives, not only generate responses.
2. **Modular architecture:** Agents, models, tools, and interfaces should remain independently extensible.
3. **Provider independence:** Avoid unnecessary coupling to a single LLM provider.
4. **Security by design:** Agents must operate within explicit permissions and boundaries.
5. **Human oversight:** Sensitive operations should support review and approval.
6. **Observability:** AI execution should be inspectable, measurable, and auditable.
7. **Practical engineering:** Prioritize reliable functionality over unnecessary architectural complexity.


