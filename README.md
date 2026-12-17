<div align="center">

# startIN

### Governed multi-agent AI that executes work, not just conversations.

Plan with specialised agents · Ground answers in your documents · Act through approved tools · Audit every step

[![CI](https://github.com/kauand3v/KoreAI/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/kauand3v/KoreAI/actions/workflows/ci.yml)
![Status: pre-alpha](https://img.shields.io/badge/status-pre--alpha-orange)
![Version 0.1.0](https://img.shields.io/badge/version-0.1.0-blue)
![Python 3.11 | 3.12](https://img.shields.io/badge/python-3.11%20%7C%203.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/backend-FastAPI-009688?logo=fastapi&logoColor=white)
![Next.js 14](https://img.shields.io/badge/control%20center-Next.js%2014-000000?logo=nextdotjs&logoColor=white)
![Docker Compose](https://img.shields.io/badge/deploy-Docker%20Compose-2496ED?logo=docker&logoColor=white)

[Overview](#product-overview) · [Architecture](#architecture) · [Features](#core-features) · [API](#api-documentation) · [Security](#security) · [Setup](#installation-and-setup) · [Roadmap](#roadmap) · [Limitations](#limitations)

</div>

---

## At a glance

| | |
|---|---|
| **What it is** | A self-hostable platform that turns an objective into a plan, runs it with specialised AI agents, grounds their answers in tenant documents, lets them act only through governed tools, and records every step. |
| **Maturity** | **Pre-alpha**, version `0.1.0`. The core platform is implemented and covered by automated tests. No release has been published yet. See [Current maturity](#current-maturity). |
| **Backend** | Python 3.11+, FastAPI, Pydantic. One process, with an asynchronous orchestration engine. |
| **Model providers** | Ollama, OpenAI (and OpenAI-compatible endpoints), Anthropic, Google Gemini. Per-agent model chains with fallback and circuit breakers. |
| **Data** | SQLite as the system of record, Qdrant for document vectors, and Redis or in-process memory as a cache. |
| **Interfaces** | REST API (OpenAPI docs at `/docs`), Slack (mentions and approval buttons), and the Control Center web app, which currently shows backend health only. |
| **Governance** | Per-tenant API keys, four fixed roles, tenant isolation, a rule-based Guardian, human approval for write actions, a gVisor code sandbox and an append-only audit log. |
| **Delivery** | Docker Compose stacks for development and production, plus a tag-triggered release workflow that publishes images to GHCR with an SBOM and build provenance. |
| **Quality gates** | Every pull request runs lint, tests, type checks and builds, and smoke-tests both Compose stacks. |

## Contents

- [Product identity](#product-identity)
- [Product overview](#product-overview)
- [Architecture](#architecture)
- [Technical stack](#technical-stack)
- [Core features](#core-features)
- [AI and agent system](#ai-and-agent-system)
- [API documentation](#api-documentation)
- [Data and storage](#data-and-storage)
- [Security](#security)
- [Project structure](#project-structure)
- [Installation and setup](#installation-and-setup)
- [Usage](#usage)
- [Testing and quality](#testing-and-quality)
- [Deployment](#deployment)
- [Roadmap](#roadmap)
- [Limitations](#limitations)
- [Further documentation](#further-documentation)

---

## Product identity

### Name

**startIN** is the product name, written exactly as shown: lower-case `start`, upper-case `IN`.

### Positioning

startIN is the **orchestration and governance layer** between an organisation's people, its AI models, its knowledge and its business systems. It is not a model and not a chat interface. It is the control plane that turns model output into executed, verifiable work. It plans the work, routes it to the right agents and models, grounds it in the right documents, holds risky actions for a human decision, and keeps a complete record of what happened.

### Purpose

Teams can hand multi-step work to AI agents and still decide what those agents can see, call and change. Every result comes back with its evidence, and every action comes back with its trail.

### Vision

AI that works inside an organisation the way a trusted colleague does. It receives objectives, has access to the right knowledge and tools, operates within explicit boundaries, asks before it acts on anything that matters, and leaves a record that anyone with the right role can inspect.

### Value proposition

| Promise | What startIN does | Where it is implemented |
|---|---|---|
| **Execution, not just answers** | A Planner breaks the objective into a dependency graph of tasks. Specialist agents execute it in parallel, and a Reviewer checks the result against the objective. | `backend/app/orchestration/`, `backend/app/agents/` |
| **Grounded in your documents** | Agents search a tenant-scoped PDF knowledge base and cite passages as `[S1]`, with the document, page and excerpt for each one. | `backend/app/knowledge/` |
| **Action under control** | Tools are denied by default and granted per agent and per tenant. Arguments are validated against a JSON Schema and checked by the Guardian, and write actions are held for human approval. | `backend/app/tools/`, `backend/app/agents/guardian.py` |
| **Provider independence** | Four model providers, per-agent model chains, ordered fallback and a circuit breaker per model. | `backend/app/core/llm/` |
| **Accountability** | Per-run execution traces, Prometheus metrics, a token and cost ledger, and an append-only audit log. | `backend/app/observability/`, `backend/app/security/audit.py` |
| **Multi-tenant by design** | API keys are bound to tenants and roles. Data, tools and agents are scoped to the tenant of the caller. | `backend/app/security/`, `backend/app/api/deps.py` |
| **Self-hosted** | Docker images, development and production Compose stacks, a release workflow and an operations runbook. | `infrastructure/`, `.github/workflows/`, `docs/deployment.md` |

### Naming in the codebase

startIN is the product name. The source code still uses its original technical identifiers, and this documentation does not change them. Every command and example below uses them exactly as they exist today:

| Identifier | Value in the repository |
|---|---|
| GitHub repository | `kauand3v/KoreAI` |
| Python package / npm package | `koreai-backend` / `koreai-frontend` |
| Container images | `ghcr.io/kauand3v/koreai-backend`, `ghcr.io/kauand3v/koreai-frontend` |
| Service name in `/health` and default `APP_NAME` | `koreai-backend` / `KoreAI` |
| Default SQLite file, Qdrant collection, cache key prefix | `koreai.db`, `koreai_chunks`, `koreai` |
| API key prefix and Prometheus metric prefix | `kai_`, `koreai_` |
| Slack app manifest name | `KoreAI` (`integrations/slack/manifest.json`) |

The file `KoreAI_ Emblema.webp` at the repository root is an earlier brand asset. It is not part of the startIN identity.

---

## Product overview

### What it is

startIN is a backend platform with a REST API. It accepts an **objective** ("Summarise the risks in this procurement notice and draft a reply to the buyer") and executes it as a **run**:

1. The **Guardian** checks the objective against policy before any model is called.
2. The **Planner** asks a language model for a structured plan of tasks, agents and dependencies, then validates it.
3. **Specialist agents** execute the tasks concurrently. They use the models routed to them, the tenant's documents and the tools they were granted.
4. The **Guardian** checks every task output, tool argument and tool result for credentials and blocked content.
5. The **Reviewer** checks the final result, and its citations, against the objective.
6. The run returns the output, a review verdict, citations, token usage, cost and a full trace.

Write actions that agents request, such as posting to Slack or updating a CRM record, are not executed. They become **approval requests** that a person with the right role approves or rejects through the API or with Slack buttons.

### The problem it addresses

| Challenge | startIN's response |
|---|---|
| A single model call cannot reliably complete multi-step work. | Planning into a validated dependency graph, parallel execution, per-task time limits and a review stage. |
| Organisational knowledge is scattered, and model answers are unverifiable. | Tenant-scoped document retrieval with page-level citations, which the Reviewer checks. |
| Letting AI act on real systems is risky. | Deny-by-default tool grants, schema validation, Guardian checks, and human approval for writes. |
| Code written by agents must not run on the host. | Code runs only through a sandbox tool, in a throwaway gVisor container with no network. |
| Dependence on one model provider creates outage and pricing risk. | Four providers, per-agent model chains, ordered fallback and circuit breakers. |
| AI execution is hard to observe, cost and audit. | Run traces, Prometheus metrics, a per-call token and cost ledger, and an append-only audit log. |
| Shared deployments leak data between customers or teams. | API keys bound to tenants, with tenant filters on every read, search, tool and approval. |

### Who it serves

- **Engineering and platform teams** that want to build governed AI workflows on their own infrastructure, without lock-in to one model provider.
- **Organisations evaluating AI automation** that need human approval, auditability and tenant isolation before agents touch real systems.
- **Technical evaluators and investors** who need a clear picture of what is built, how it is built and how mature it is. This document separates verified capabilities from plans throughout.

### Key capabilities

- Multi-agent orchestration: planning, concurrent execution of a task graph, and result review.
- Single-agent execution when the caller names an agent.
- Retrieval over PDF documents with citations to the document and page.
- Conversation memory and persistent task memory.
- Governed tool use: REST connectors, Slack tools and a sandboxed Python tool, with human approvals.
- Multi-provider model routing with fallback, circuit breakers and caching.
- Per-tenant API keys, roles, tenant permissions and an audit log.
- Traces, metrics, and token and cost accounting.
- Cancel and resume for runs, automatic retries after provider outages, and graceful shutdown.
- Online SQLite backups, production Compose stack and release pipeline.

### Reference use case: document intelligence

The first scenario used to shape and validate the platform is document analysis, for example a public procurement notice. A user uploads the notice as a PDF and asks startIN to find the submission deadline, the mandatory documentation and the eligibility requirements, and to flag risks. Each finding comes back with citations to the pages it came from. Every piece of this flow is implemented today: PDF ingestion, retrieval, the Researcher agent, citations and review. The platform itself is not limited to procurement or to documents.

### Current maturity

startIN is **pre-alpha**:

- **Built and tested:** the backend core, meaning orchestration, agents, knowledge, memory, tools, approvals, Slack, security, observability, routing, caching and reliability. All of it is covered by automated tests that run in CI.
- **Scripted and smoke-tested in CI:** the production Compose stack.
- **Not yet in place:** no version tag or release has been published, and no production deployment is documented. The Control Center shows backend health only. Several enterprise capabilities are planned (see [Roadmap](#roadmap) and [Limitations](#limitations)).

Treat startIN as a well-tested engineering foundation, not as a production service.

---

## Architecture

### System overview

startIN is deliberately **one backend process**: a FastAPI application whose components run in-process. It relies on three data services (SQLite, Qdrant and Redis), and it calls external model providers and business systems over HTTP. The Control Center is a separate Next.js application. Its server calls the backend, so browsers never call the backend directly.

```mermaid
flowchart LR
    subgraph Clients["Clients"]
        APIC["API clients<br/>(services, scripts, curl)"]
        SLK["Slack workspace"]
        WEB["Web browser"]
    end

    subgraph CC["Control Center · Next.js"]
        UI["Overview page"]
        HP["Server route /api/health"]
    end

    subgraph BE["startIN backend · FastAPI (single process)"]
        MW["Request middleware<br/>request id · timing · logging"]
        AUTH["Authentication · RBAC<br/>tenant resolution"]
        API["REST routers<br/>/api/v1/*"]
        ORCH["Orchestration engine<br/>Planner · dispatcher · Reviewer"]
        AG["Specialist agents<br/>researcher · analyst · developer<br/>creative · browser"]
        GRD["Guardian<br/>rule-based policy checks"]
        TL["Tool executor<br/>registry · grants · approvals"]
        KN["Knowledge service<br/>ingestion · retrieval · citations"]
        MR["Model router<br/>routes · fallback · breakers · cache"]
        OBS["Observability<br/>traces · metrics · usage · audit"]
    end

    subgraph Data["Data services"]
        SQL[("SQLite<br/>system of record")]
        QD[("Qdrant<br/>document vectors")]
        RD[("Redis<br/>cache")]
    end

    subgraph Ext["External services"]
        LLM["Model providers<br/>Ollama · OpenAI · Anthropic · Gemini"]
        REST["REST connectors<br/>CRM, document services, ..."]
        SAPI["Slack Web API"]
        SBX["Docker + gVisor sandbox"]
    end

    APIC --> MW
    SLK -->|"signed events and interactions"| MW
    WEB --> UI --> HP -->|"GET /health"| MW
    MW --> AUTH --> API
    API --> ORCH
    API --> KN
    API --> TL
    ORCH --> GRD
    ORCH --> AG
    AG --> MR
    AG --> TL
    AG --> KN
    TL --> GRD
    KN --> MR
    MR --> LLM
    MR <--> RD
    KN --> QD
    TL --> REST
    TL --> SAPI
    TL --> SBX
    ORCH --> SQL
    TL --> SQL
    AUTH --> SQL
    OBS --> SQL
```

Signed Slack requests skip API-key authentication. Each one is verified against the Slack signing secret instead.

### Components and responsibilities

| Component | Package | Responsibility |
|---|---|---|
| **Application factory** | `app/main.py` | Builds the FastAPI app and wires services according to feature flags. Mounts routers only when their feature is enabled, and manages startup, draining and shutdown. |
| **API layer** | `app/api/` | REST routers, authentication and tenant dependencies, and permission checks on every route (`deps.py`). |
| **Orchestration** | `app/orchestration/` | Planner and plan validation, the run engine (dispatch, concurrency, timeouts, retries, cancel and resume, budgets), and run and task state with checked transitions. |
| **Agents** | `app/agents/` | The agent execution interface, LLM-backed specialists, the Knowledge-enabled Researcher, the Browser agent, the Reviewer, the Guardian and the registry. |
| **Model layer** | `app/core/llm/` | Provider adapters (Ollama, OpenAI, Anthropic, Google), the neutral chat and tool-calling types, routing, fallback, circuit breakers, embeddings and the price table. |
| **Knowledge** | `app/knowledge/` | PDF extraction, chunking, the Qdrant vector store, background ingestion, retrieval and citation numbering. |
| **Memory** | `app/memory/` | Conversation memory and task memory (persisted runs) in SQLite. |
| **Tools** | `app/tools/` | Tool registry, tools file, per-agent permissions, approval policy, executor, approval store, REST connectors and the sandbox tool. |
| **Integrations** | `app/integrations/slack/` | Slack client, Slack tools, mention handling, approval buttons and request-signature verification. |
| **Security** | `app/security/` | API keys and authentication, roles, tenant permissions, audit log, secret handling, code sandbox and the operator CLI. |
| **Observability** | `app/observability/` | Request middleware, run traces, Prometheus metrics, and the token and cost ledger. |
| **Core services** | `app/core/` | Settings, logging, the SQLite helper, tenant ids, outbound address checks, the cache, readiness and shutdown, and backups. |
| **Control Center** | `frontend/` | Next.js app with a backend health overview and a server-side health proxy. |

### Request lifecycle

A run is asynchronous. The API answers `202 Accepted` with the new run as soon as it is admitted, and the client polls until the run reaches a final status.

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant API as API layer
    participant O as Orchestrator
    participant G as Guardian
    participant S as Run store
    participant P as Planner
    participant A as Specialist agents
    participant R as Reviewer

    C->>API: POST /api/v1/runs with objective
    API->>API: assign X-Request-ID
    API->>API: authenticate key, resolve tenant and role
    API->>API: require runs:write, check run capacity (429 if full)
    API->>O: submit run
    O->>G: check objective (length, blocked patterns)
    O->>S: save run with status planning
    O-->>C: 202 Accepted with the run
    Note over O,R: The rest runs in the background
    O->>P: request a JSON plan (with conversation history)
    P-->>O: validated plan
    O->>A: dispatch ready tasks concurrently
    A-->>O: task outputs, checked by the Guardian
    O->>R: review the aggregated result and its citations
    R-->>O: verdict (approved, summary, issues)
    O->>S: persist the completed run
    C->>API: GET /api/v1/runs/{id}
    API-->>C: output, citations, review, usage, cost
```

### Run lifecycle

Every run and task moves through checked status transitions. An illegal transition raises an error instead of corrupting state.

```mermaid
stateDiagram-v2
    [*] --> planning
    planning --> running: valid plan
    planning --> failed: blocked by Guardian or planning error
    planning --> cancelled: cancel request
    running --> reviewing: all tasks succeeded
    running --> completed: review disabled
    running --> failed: task failed, run timeout or token budget
    running --> cancelled: cancel request
    reviewing --> completed: verdict attached
    reviewing --> failed: review error
    reviewing --> cancelled: cancel request
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
```

Tasks move from `pending` to `running`, and then to `succeeded` or `failed`. A task is `skipped` when a task it depends on did not succeed. A `failed` or `cancelled` run can be **resumed** as a new run that reuses the tasks that succeeded.

### How the components interact

- **Feature flags shape the process.** `RUNS_API_ENABLED` mounts the runs, audit, usage and Slack routers and opens the SQLite database. `MEMORY_ENABLED`, `KNOWLEDGE_ENABLED` and `TOOLS_ENABLED` add their services and routers, and each requires the runs API. Invalid combinations stop the backend at startup.
- **Configuration is validated at startup.** Unknown model routes, providers without credentials, invalid tools files, grants that match nothing, and tenant permission files that name unknown agents or tools all prevent startup instead of failing later.
- **One Guardian instance** serves the orchestrator, the tool executor and the model router. Answers the Guardian would block are never cached.
- **The model router is shared.** Each agent, the Planner and the Reviewer get a client bound to their own route, so `MODEL_ROUTES` can give each one a different model chain.
- **Every model call is metered.** Calls for planning, tasks, review and embeddings are recorded with their tenant, run and task, and priced from configuration.

---

## Technical stack

| Layer | Technology | Notes |
|---|---|---|
| **Backend language** | Python 3.11+ | CI tests 3.11 and 3.12. The container image uses Python 3.12. |
| **Web framework** | FastAPI, Uvicorn | OpenAPI schema and interactive docs at `/docs`. |
| **Validation and settings** | Pydantic v2, pydantic-settings | Environment variables, `.env` files and `<NAME>_FILE` secrets. |
| **HTTP client** | httpx | Used for every model provider, Qdrant, Slack, REST connectors and the Browser agent. No vendor SDKs are used. |
| **Tool schemas** | jsonschema | Validates tool arguments. |
| **PDF parsing** | pypdf (≥ 7.1.1) | Text-layer extraction. |
| **Metrics** | prometheus-client | `GET /metrics`. |
| **Cache client** | redis-py | `CACHE_BACKEND=redis`. |
| **Relational storage** | SQLite (Python `sqlite3`, WAL mode) | API keys, audit, usage, approvals, documents registry, conversations and runs. |
| **Vector database** | Qdrant v1.20.4 (REST API) | Pinned in Compose and CI. |
| **Cache** | Redis 8.12 (Alpine) | Pinned in Compose and CI. No persistence. |
| **Model providers** | Ollama (`/api/chat`, `/api/embed`), OpenAI Chat Completions and Embeddings (or any OpenAI-compatible endpoint), Anthropic Messages API, Google Gemini `generateContent` | Tool calling is translated for all four providers. Embeddings come from Ollama or OpenAI. |
| **Integrations** | Slack Web API, Events API, Interactivity; generic REST connectors | No vendor-specific connector is built in. |
| **Code sandbox** | Docker CLI with the gVisor `runsc` runtime, `python:3.12-slim` image | Runs on a host prepared for it. |
| **Frontend** | Next.js 14 (App Router, standalone output), React 18, TypeScript 5, Tailwind CSS 3, Zod | The `/dashboard` prototype also uses Recharts, Zustand and React Hook Form. |
| **Quality tooling** | pytest, Ruff (lint and format), ESLint, `tsc`, Vitest, Testing Library | |
| **Containers** | Docker multi-stage images, non-root users, health checks | Backend `python:3.12-slim`, frontend `node:20-alpine`. |
| **Orchestration** | Docker Compose (development and production stacks) | The production stack needs Compose 2.24 or newer. |
| **CI/CD** | GitHub Actions, GitHub Container Registry, Buildx SBOM and provenance attestations | `ci.yml`, `release.yml`. |

Not used: LangChain or other agent frameworks, Node.js API gateways, WebSockets and PostgreSQL. A PostgreSQL container is started by the development stack but is not used by the backend yet.

---

## Core features

Each capability is classified by what the code does today:

| Status | Meaning |
|---|---|
| **Functional** | Implemented, covered by tests and usable today. Most features are opt-in through a flag. |
| **Partial** | Implemented and tested, with documented functional limits. |
| **Experimental** | Prototype or simulated code that is not wired into the product. |
| **In progress** | Being built on a branch and not merged. |
| **Planned** | Not implemented. |

### Orchestration and agents

| Capability | Status | Notes |
|---|---|---|
| Planned multi-agent runs (Planner, task graph, concurrency) | **Functional** | `MAX_PARALLEL_AGENTS`, `MAX_PLAN_TASKS`, per-task time limit. |
| Single-agent runs (`"agent": "developer"`) | **Functional** | The planner is skipped. |
| Result review by the Reviewer agent | **Functional** | Structured verdict. A rejected result still completes, with the verdict attached. |
| Guardian policy checks | **Functional** | Rule-based with no model call. Covers objectives, outputs, tool data and cited passages. |
| Browser agent (web data extraction) | **Partial** | Static HTML and plain text from allowlisted domains only. No JavaScript rendering. |
| Task retries after provider outages | **Functional** | Never after a tool call or approval request, so an action is never repeated. |
| Cancel and resume runs | **Functional** | Resume reuses the tasks that succeeded. |
| Run time limit and token budget | **Functional** | `RUN_TIMEOUT_SECONDS`, `RUN_MAX_TOKENS`. |
| Streaming of results | **Planned** | Clients poll today. |

### Knowledge and memory

| Capability | Status | Notes |
|---|---|---|
| PDF ingestion (upload, background processing, status) | **Partial** | PDF only, text layer only. No OCR. |
| Chunking, embeddings and Qdrant storage | **Functional** | Page-bounded chunks. Vectors are filtered by embedding model. |
| Retrieval for the Researcher, with citations | **Functional** | `[S1]` labels, consistent across all agents of a run, and checked by the Reviewer. |
| Search API | **Functional** | `POST /api/v1/knowledge/search`. |
| Conversation memory | **Functional** | Recent messages are given to the Planner and agents. |
| Task memory (runs persisted across restarts) | **Functional** | Runs interrupted by a restart are marked failed and can be resumed. |
| Other document formats, OCR, Graph RAG, episodic memory | **Planned** | |

### Tools and integrations

| Capability | Status | Notes |
|---|---|---|
| Controlled tool registry and executor | **Functional** | Deny by default, JSON Schema validation, time limits, result size caps. |
| Human approval of write actions (API) | **Functional** | Compare-and-set decisions, so the tool runs once. Requests expire. |
| Generic REST connectors (declared in a tools file) | **Partial** | Works with any REST API declared in the tools file. No vendor-specific connectors. |
| Slack: tools, mentions that start runs, approval buttons | **Partial** | One workspace per tenant. Slack users are not mapped to roles. Threads are not mapped to conversations. |
| Sandboxed Python execution (`sandbox.run_python`) | **Partial** | Requires a host with Docker and gVisor. Not available inside the Compose backend container. |
| Database tools, marketplace, third-party agent integrations | **Planned** | |

### Security and governance

| Capability | Status | Notes |
|---|---|---|
| Per-tenant API keys (hashed, expiring, revocable) | **Functional** | Managed with an operator CLI. There is no HTTP key management. |
| Role-based access control (viewer, member, approver, admin) | **Functional** | The four roles are fixed. |
| Tenant isolation | **Functional** | Covers runs, traces, conversations, documents, approvals, audit and tools. |
| Tenant-level agent and tool permissions | **Functional** | Narrows per-agent grants and never widens them. |
| Secrets from files, log redaction | **Functional** | `<NAME>_FILE` support for every secret. |
| Append-only audit log | **Functional** | Stored in SQLite and also emitted as JSON log lines. |
| Request rate limiting | **Planned** | Only concurrency caps exist today (see [Security](#security)). |
| User accounts, single sign-on, custom roles | **Planned** | |

### Models, observability and operations

| Capability | Status | Notes |
|---|---|---|
| Ollama, OpenAI, Anthropic and Google adapters, with tool calling | **Functional** | Hosted providers are registered only when their key is set. |
| Per-agent model routes, fallback, circuit breakers | **Functional** | `MODEL_ROUTES`, `LLM_CIRCUIT_*`. |
| Redis or in-memory cache for embeddings and chat answers | **Functional** | Keys include the tenant. Chat caching is off by default. |
| Run traces, Prometheus metrics | **Functional** | No OpenTelemetry exporter. |
| Token and cost tracking | **Functional** | Costs are tracked but not capped. There are no built-in prices. |
| Readiness endpoint and graceful shutdown | **Functional** | `GET /ready`, `SHUTDOWN_GRACE_SECONDS`. |
| Online SQLite backups | **Functional** | `python -m app.core.backup`. |
| Release workflow and production Compose stack | **Functional** | Smoke-tested in CI. No release has been tagged yet. |
| Control Center: backend health overview | **Partial** | Health status only. No run, document or approval screens. |
| Control Center: `/dashboard` | **Experimental** | Earlier prototype with simulated data. Not connected to the backend. |
| Go gateway prototype | **Experimental** | Evaluated and not adopted ([evaluation](docs/go-gateway-evaluation.md)). |
| Multimodal capabilities (Phase 7) | **In progress** | Foundation only. No user-facing multimodal feature yet. |
| PostgreSQL persistence, multiple backend replicas | **Planned** | |

---

## AI and agent system

### Agent roles

| Agent | Type | Responsibility | Model route |
|---|---|---|---|
| **Planner** | LLM | Turns the objective into a JSON plan. Each task has an `id`, an `agent`, an `instruction` and its `depends_on` list. The Planner only sees the agents, and their tools, that the tenant may use. | `planner` |
| **Researcher** | LLM specialist | Investigates a question. With knowledge enabled, it searches the tenant's documents and cites the passages it uses. | `researcher` |
| **Analyst** | LLM specialist | Analyses data, identifies patterns, risks and conclusions. | `analyst` |
| **Developer** | LLM specialist | Writes, explains and reviews code. It never executes code itself. Code runs only through the sandbox tool, and only when granted. | `developer` |
| **Creative** | LLM specialist | Drafts, summaries, reports and other written output. | `creative` |
| **Browser** | LLM with a safe fetcher | Fetches the pages named in its task, from allowlisted domains, and extracts the requested data. Off unless `BROWSER_ALLOWED_DOMAINS` is set. | `browser` |
| **Reviewer** | LLM | Checks the final result against the objective, and checks cited claims against their passages. Returns `approved`, `summary` and `issues`. | `reviewer` |
| **Guardian** | Rule-based, no LLM | Enforces objective length and blocked patterns. Detects credentials, private keys and blocked patterns in outputs, tool arguments, tool results and cited passages. Findings name the rule, never the text. | none |

### Orchestration

```mermaid
flowchart TD
    OBJ(["Objective"]) --> G1{"Guardian:<br/>objective allowed?"}
    G1 -- no --> FB(["Run failed: blocked"])
    G1 -- yes --> NAMED{"Agent named<br/>in the request?"}
    NAMED -- yes --> ONE["One-task plan<br/>(single-agent mode)"]
    NAMED -- no --> PLAN["Planner: LLM returns a JSON plan<br/>tasks, agents, dependencies"]
    PLAN --> VALID{"Plan valid?<br/>known agents, unique ids,<br/>no missing or circular deps,<br/>at most MAX_PLAN_TASKS"}
    VALID -- "no, first attempt" --> PLAN
    VALID -- "no, second attempt" --> FP(["Run failed"])
    VALID -- yes --> DISPATCH
    ONE --> DISPATCH["Dispatcher<br/>start tasks whose dependencies succeeded<br/>at most MAX_PARALLEL_AGENTS at once"]
    DISPATCH --> TASK["Agent task<br/>routed model, granted tools,<br/>document retrieval for the Researcher"]
    TASK --> G2{"Guardian:<br/>output clean?"}
    G2 -- no --> TF["Task failed, output dropped<br/>dependent tasks skipped"]
    G2 -- yes --> MORE{"Tasks left?"}
    MORE -- yes --> DISPATCH
    TF --> FT(["Run failed"])
    MORE -- no --> AGG["Aggregate outputs of tasks<br/>that nothing depends on"]
    AGG --> REV["Reviewer verdict<br/>approved, summary, issues"]
    REV --> DONE(["Run completed with verdict"])
```

**Planning.** When the caller names an agent, the objective goes straight to that agent as a one-task plan. Otherwise the Planner produces a plan, and the plan is validated. An invalid plan is sent back to the model once, together with the validation error.

**Execution.** A task starts once every task it depends on has succeeded. It receives their outputs and citations as data, not as instructions. Independent tasks run concurrently up to `MAX_PARALLEL_AGENTS`, and each task runs within `AGENT_TASK_TIMEOUT_SECONDS`. When a task fails, the tasks that depend on it are skipped.

**Review.** The outputs of the leaf tasks form the result. The Reviewer returns a structured verdict. A rejected result still completes, with the verdict attached, so the caller decides what to do with it. When `REVIEW_RESULTS=false`, the review stage is skipped.

### Memory

| Kind | Behaviour |
|---|---|
| **Conversation memory** (`MEMORY_ENABLED`) | A run started with a `conversation_id` gives the Planner and every agent the conversation's last `MEMORY_HISTORY_MESSAGES` messages (default 10), within `MEMORY_HISTORY_MAX_CHARS` (default 12,000), with citation labels removed. Follow-up questions therefore work. A completed run appends its objective and its result, with citations. Failed runs are not appended. |
| **Task memory** (`MEMORY_ENABLED`) | Every run is written to SQLite when it starts and when it finishes. The record includes the plan, tasks, outputs, citations, review and usage. Runs survive restarts. A run that was active when the process stopped is marked failed at the next start and can be resumed. |
| **Without memory** | Runs live in process memory and are lost on restart. |
| **Document knowledge** (`KNOWLEDGE_ENABLED`) | Long-term, tenant-scoped knowledge from uploaded PDFs, retrieved by the Researcher (see [Data and storage](#data-and-storage)). |

### Tools and governance

Agents use tools through native tool calling. Each agent runs a bounded loop: the model may request tool calls, each call passes through the tool executor, and the results go back to the model. A task may make at most `TOOL_MAX_CALLS_PER_TASK` calls.

```mermaid
flowchart TD
    REQ["Agent requests a tool call"] --> PERM{"Granted to this agent<br/>and allowed for this tenant?"}
    PERM -- no --> DENY["Refused<br/>reason returned to the model"]
    PERM -- yes --> SCHEMA{"Arguments valid<br/>against the JSON Schema?"}
    SCHEMA -- no --> DENY
    SCHEMA -- yes --> GARG{"Guardian: arguments free of<br/>credentials and blocked patterns?"}
    GARG -- no --> DENY
    GARG -- yes --> APPROVE{"Needs human approval?<br/>write tools by default"}
    APPROVE -- yes --> HOLD["Approval request stored<br/>status pending_approval<br/>tool NOT executed"]
    APPROVE -- no --> EXEC["Execute within TOOL_TIMEOUT_SECONDS"]
    EXEC --> GRES["Guardian checks the result or error<br/>capped at TOOL_MAX_RESULT_CHARS"]
    GRES --> BACK["Result returned to the model"]
    DENY --> BACK
    HOLD --> BACK
    HOLD -.-> DECIDE["Approver decides through<br/>/api/v1/approvals or Slack buttons"]
    DECIDE -.->|approve| RUNONCE["Permission, schema and Guardian<br/>checked again, then executed once"]
```

- **Tool sources.**
  - REST connectors declared in a tools file. Tools are named `<connector>.<operation>`, and the model only fills in arguments.
  - Slack tools: `slack.post_message` and `slack.read_messages`.
  - The sandbox tool, `sandbox.run_python`.
- **Grants.** The tools file maps each agent to tool names or `<connector>.*`. An agent without a grant has no tools. An optional tenant permissions file further narrows which agents and tools each tenant's runs may use.
- **Approvals.** `write` tools need approval by default and `read` tools do not. Each tool can override this. Runs never wait for a decision: the run finishes and reports that the action is pending. Approving runs the stored call once, even if two approvers act at the same time.
- **Records.** Each task records every call: the tool, its arguments, its status (`executed`, `failed`, `denied` or `pending_approval`), and the result or error. The run lists the ids of its approval requests.

### Model routing and resilience

```mermaid
flowchart TD
    CALL["Chat request from the Planner,<br/>an agent or the Reviewer"] --> CHAIN["Resolve the model chain<br/>MODEL_ROUTES for the route, or<br/>DEFAULT_MODEL then FALLBACK_MODEL"]
    CHAIN --> CACHE{"Cached answer?<br/>key covers tenant and full request"}
    CACHE -- hit --> OUT["Return the answer<br/>no model call, no usage recorded"]
    CACHE -- miss --> NEXT["Next model in the chain"]
    NEXT --> BRK{"Circuit breaker open?"}
    BRK -- open --> SKIP["Skip the model<br/>noted in trace and metrics"]
    SKIP --> LEFT
    BRK -- "closed or half-open" --> PROV["Call the provider"]
    PROV -- success --> STORE["Cache complete text answers<br/>when enabled and Guardian-clean"]
    STORE --> OUT
    PROV -- "outage, timeout, 5xx, 429,<br/>auth error, empty answer" --> LEFT{"Another model<br/>in the chain?"}
    PROV -- "content refusal or<br/>invalid request" --> ERR["Raise the error<br/>no fallback"]
    LEFT -- yes --> NEXT
    LEFT -- no --> ALL["AllModelsFailedError"]
```

Each model has its own circuit breaker. After `LLM_CIRCUIT_FAILURES` consecutive failures (default 5), the breaker skips that model for `LLM_CIRCUIT_COOLDOWN_SECONDS` (default 30). After the cooldown, a single test request is let through. A task whose whole model chain was unavailable or rate limited is retried up to `AGENT_TASK_RETRIES` times, with a growing wait between attempts.

### Execution controls

| Control | Setting | Default |
|---|---|---|
| Concurrent tasks within a run | `MAX_PARALLEL_AGENTS` | 5 |
| Tasks per plan | `MAX_PLAN_TASKS` | 8 |
| Time limit per task | `AGENT_TASK_TIMEOUT_SECONDS` | 120 s |
| Time limit per run | `RUN_TIMEOUT_SECONDS` | 600 s |
| Token budget per run | `RUN_MAX_TOKENS` | none |
| Tool calls per task | `TOOL_MAX_CALLS_PER_TASK` | 5 |
| Runs in flight (global, per tenant) | `RUNS_API_MAX_ACTIVE`, `RUNS_MAX_ACTIVE_PER_TENANT` | 10, none |
| Task retries after provider outages | `AGENT_TASK_RETRIES`, `AGENT_TASK_RETRY_BACKOFF_SECONDS` | 1, 2 s (doubling) |

When a run hits its time limit or token budget, the event is logged, counted in `/metrics` and audited as `run.limit_exceeded`. Requests refused because run capacity is full are counted in `/metrics`.

---

## API documentation

The backend serves an OpenAPI schema at `/openapi.json` and interactive documentation at `/docs`. All paths below are relative to the backend base URL (for example `http://localhost:8000`).

### Enabling the API

Only `/health`, `/ready` and the documentation are always mounted. Everything else is **off by default**, because every run spends model tokens:

| Flag | Mounts |
|---|---|
| `RUNS_API_ENABLED=true` | `/api/v1/runs`, `/api/v1/audit`, `/api/v1/usage`, `/api/v1/integrations/slack/*` |
| `MEMORY_ENABLED=true` | `/api/v1/conversations` (requires the runs API) |
| `KNOWLEDGE_ENABLED=true` | `/api/v1/knowledge/*` (requires the runs API, Qdrant and an embedding model) |
| `TOOLS_ENABLED=true` | `/api/v1/tools`, `/api/v1/approvals` (requires the runs API and a tools file) |
| `METRICS_ENABLED=true` | `/metrics` (requires `METRICS_TOKEN`) |

### Authentication

Send an API key as `X-API-Key: <key>` or as `Authorization: Bearer <key>`. Two modes are available, selected with `AUTH_MODE`:

| Mode | Use | Tenant |
|---|---|---|
| `shared_key` (default) | Development only. One `RUNS_API_KEY` of at least 32 characters. Refused at startup with `ENVIRONMENT=production`. | Named by the caller in `X-Tenant-ID`. The shared key has the `admin` role. |
| `api_keys` | Any shared or production deployment. Each key belongs to one tenant and has a role. | Taken from the key. An `X-Tenant-ID` header naming another tenant is refused with `403`. |

Keys look like `kai_<id>_<secret>`. Only their SHA-256 hash is stored. Operators manage keys on the command line, and keys can be given an expiry:

```bash
python -m app.security keys create --tenant acme --name "crm sync" --role member --expires-in-days 90
python -m app.security keys list --tenant acme
python -m app.security keys revoke <key id>
```

Tenant ids are 1 to 64 characters long and may contain letters, digits, `_`, `.` and `-`.

### Roles and permissions

Each role includes the permissions of the roles above it in the table:

| Permission | `viewer` | `member` (default) | `approver` | `admin` |
|---|:-:|:-:|:-:|:-:|
| `runs:read`, `conversations:read`, `documents:read`, `tools:read` | ✓ | ✓ | ✓ | ✓ |
| `runs:write`, `conversations:write`, `documents:write` | | ✓ | ✓ | ✓ |
| `approvals:decide` | | | ✓ | ✓ |
| `audit:read`, `usage:read` | | | | ✓ |

### Endpoints

| Method | Path | Permission | Purpose |
|---|---|---|---|
| `GET` | `/health` | none | Liveness: the process is up. |
| `GET` | `/ready` | none | Readiness: database required, cache and vector store optional. |
| `POST` | `/api/v1/runs` | `runs:write` | Start a run. Returns `202` with the run. |
| `GET` | `/api/v1/runs` | `runs:read` | Recent runs of the tenant (`limit` 1 to 100, default 20). |
| `GET` | `/api/v1/runs/{run_id}` | `runs:read` | Run state, output, citations, review, usage and cost. |
| `GET` | `/api/v1/runs/{run_id}/trace` | `runs:read` | Execution trace spans. |
| `POST` | `/api/v1/runs/{run_id}/cancel` | `runs:write` | Stop a run in progress. |
| `POST` | `/api/v1/runs/{run_id}/resume` | `runs:write` | Start a new run from a failed or cancelled one. Returns `202`. |
| `GET` | `/api/v1/audit` | `audit:read` | Audit events of the tenant (`action`, `since`, `limit` up to 500). |
| `GET` | `/api/v1/usage` | `usage:read` | Calls, tokens and cost (`group_by` = `model`, `day` or `run`; `since`, `until`). |
| `POST` | `/api/v1/conversations` | `conversations:write` | Create a conversation. Returns `201`. |
| `GET` | `/api/v1/conversations` | `conversations:read` | List conversations. |
| `GET` | `/api/v1/conversations/{conversation_id}` | `conversations:read` | Messages, with citations. |
| `DELETE` | `/api/v1/conversations/{conversation_id}` | `conversations:write` | Delete a conversation. Returns `204`. |
| `POST` | `/api/v1/knowledge/documents?filename=...` | `documents:write` | Upload a PDF as the raw request body. Returns `202`. |
| `GET` | `/api/v1/knowledge/documents` | `documents:read` | List documents (`limit` up to 200). |
| `GET` | `/api/v1/knowledge/documents/{document_id}` | `documents:read` | Status: `processing`, `ready`, or `failed` with the reason. |
| `DELETE` | `/api/v1/knowledge/documents/{document_id}` | `documents:write` | Delete a document and its vectors. Returns `204`. |
| `POST` | `/api/v1/knowledge/search` | `documents:read` | Retrieve passages (`query`, optional `top_k` from 1 to 20). |
| `GET` | `/api/v1/tools` | `tools:read` | Tools, schemas, approval rules and the agents allowed to call each one. |
| `GET` | `/api/v1/approvals` | `tools:read` | Approval requests (`status`, `run_id`, `limit`). |
| `GET` | `/api/v1/approvals/{approval_id}` | `tools:read` | One approval request. |
| `POST` | `/api/v1/approvals/{approval_id}/approve` | `approvals:decide` | Approve the request and execute the tool. |
| `POST` | `/api/v1/approvals/{approval_id}/reject` | `approvals:decide` | Reject the request, with an optional `reason`. |
| `POST` | `/api/v1/integrations/slack/events` | Slack signature | Slack Events API (mentions). |
| `POST` | `/api/v1/integrations/slack/interactions` | Slack signature | Slack approval buttons. |
| `GET` | `/metrics` | `Bearer <METRICS_TOKEN>` | Prometheus metrics. |

Conversation, knowledge, audit and usage routes require a tenant. With the shared key, provide it in `X-Tenant-ID`. Each Slack endpoint answers `404` unless its Slack feature is configured.

### Request and response examples

The responses below were captured from the backend in `api_keys` mode. Identifiers are shortened.

**Start a run**

```bash
curl -X POST http://localhost:8000/api/v1/runs \
  -H "Authorization: Bearer $STARTIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{"objective": "Summarise the main risks of a fixed-price contract."}'
```

```json
{
  "id": "44795011e154...",
  "objective": "Summarise the main risks of a fixed-price contract.",
  "tenant_id": "acme",
  "conversation_id": null,
  "created_by": "key:b298bdeac477",
  "resumed_from": null,
  "status": "planning",
  "plan": null,
  "tasks": [],
  "output": null,
  "error": null,
  "review": null,
  "guardian_findings": [],
  "cost": null,
  "created_at": "2026-12-17T14:56:30.279722Z",
  "finished_at": null,
  "trace_id": "2a54e81bd9aa...",
  "citations": [],
  "approval_requests": [],
  "usage": {"prompt_tokens": 0, "completion_tokens": 0}
}
```

`RunRequest` fields:

- `objective` (required, non-empty).
- `agent` (optional). Names one agent and skips planning.
- `conversation_id` (optional). Requires `MEMORY_ENABLED`.

**Poll the run** with `GET /api/v1/runs/{id}` until `status` is `completed`, `failed` or `cancelled`. A completed run carries:

- `output`, the aggregated result.
- `review.verdict`, with `approved`, `summary` and `issues`.
- `tasks[]`, with each task's agent, model, status, output, usage, tool calls and attempts.
- `citations[]`, with label, document, file name, page, excerpt and score.
- `usage` and `cost`.

A run that cannot finish is reported on the run itself, not as an HTTP error. For example, when no model provider is reachable:

```json
{
  "status": "failed",
  "error": "planning failed: LLM call failed: all models failed: ollama/llama3.1: [ollama] network error calling http://127.0.0.1:9/api/chat: All connection attempts failed",
  "cost": {"currency": "USD", "amount": 0.0, "priced_calls": 0, "unpriced_calls": 0}
}
```

**Search documents**

```bash
curl -X POST http://localhost:8000/api/v1/knowledge/search \
  -H "Authorization: Bearer $STARTIN_KEY" -H "Content-Type: application/json" \
  -d '{"query": "submission deadline", "top_k": 3}'
# {"results": [{"chunk_id": "...", "document_id": "...", "filename": "notice.pdf",
#               "page": 3, "chunk_index": 0, "text": "...", "score": 0.82}]}
```

**Cited output of a knowledge-backed run**

```json
"output": "The submission deadline is 12 March 2026 at 10:00 [S1].",
"citations": [{"label": "S1", "document_id": "...", "filename": "notice.pdf", "page": 3,
               "chunk_id": "...", "score": 0.82, "excerpt": "The submission deadline is ..."}]
```

### Error handling

Errors use FastAPI's standard body: `{"detail": "<message>"}`. Request validation errors return a list of field errors instead. Responses observed from the running backend:

```json
{"detail": "missing or invalid API key"}
{"detail": "this key acts for tenant 'acme', not 'globex'"}
{"detail": "the viewer role does not allow runs:write"}
{"detail": "unknown agent 'pilot' (available: analyst, creative, developer, researcher)"}
{"detail": "run stopped before it had a plan: start a new run instead"}
{"detail": [{"type": "string_too_short", "loc": ["body", "objective"], "msg": "String should have at least 1 character", "input": "", "ctx": {"min_length": 1}}]}
```

| Status | When |
|---|---|
| `401` | Missing, unknown, revoked or expired API key (with `WWW-Authenticate: Bearer`). Also an invalid metrics token or an invalid or stale Slack signature. |
| `403` | The key acts for another tenant, the role lacks the permission, or the named agent is not available for the tenant. |
| `404` | Resource not found. Another tenant's resources also return `404`, as if they did not exist. Also returned for features that are not configured. |
| `409` | Cancelling a finished run, resuming a run that cannot be resumed, deciding an approval that is no longer pending, or a document in a state that does not allow the operation. |
| `413` | PDF larger than `KNOWLEDGE_MAX_UPLOAD_BYTES` (20 MiB by default). |
| `415` | Upload is not `application/pdf`. |
| `422` | Invalid request: blank objective, unknown agent, missing `X-Tenant-ID` where one is required, or a schema violation. |
| `429` | Run capacity reached (global or per tenant), or ingestion capacity reached. |
| `503` | The server is shutting down, the vector store is unavailable, or `/ready` is not ready. |

Every response carries `X-Request-ID` (kept from the request when valid) and `X-Process-Time-Ms`. The request id also appears in every log line and audit event.

---

## Data and storage

### Storage map

| Store | Technology | What it holds | Durability |
|---|---|---|---|
| **System of record** | SQLite at `SQLITE_PATH` (WAL mode) | `api_keys` (SHA-256 hashes), `audit_events`, `llm_usage`, `tool_approvals`, `documents` (registry), `conversations`, `conversation_messages`, `runs` (task memory) | Durable. Opened whenever the runs API is on. Each store creates its tables when its feature is enabled. Back it up with `python -m app.core.backup`. |
| **Vector store** | Qdrant (REST) | One collection shared by all tenants (`koreai_chunks` by default). Cosine distance. Each payload holds the tenant, document, file name, page, text and embedding model. Keyword indexes on `tenant_id` (marked `is_tenant`) and `document_id`. | Rebuildable by uploading the documents again. Only used with `KNOWLEDGE_ENABLED`. |
| **Cache** | Redis (`CACHE_BACKEND=redis`) or in-process LRU (`memory`) | Embeddings, cached for 7 days by default. Complete chat answers only when `LLM_CACHE_TTL_SECONDS` is above 0. | Ephemeral. Redis keeps nothing on disk in either Compose stack. |
| **Process memory** | Python | Active run tasks, run state when task memory is off, circuit breakers, Prometheus counters. | Lost on restart. |
| **PostgreSQL** | `postgres:16-alpine` (development stack only) | Nothing. The backend does not use it yet. | Planned for multi-replica persistence. |

### Document ingestion and retrieval

```mermaid
flowchart LR
    subgraph ING["Ingestion (background)"]
        UP["POST /api/v1/knowledge/documents<br/>raw PDF body"] --> VAL["Validate content type,<br/>PDF signature and size"]
        VAL --> EXT["Extract text page by page<br/>pypdf in a worker thread"]
        EXT --> CHK["Chunk each page<br/>1,000 chars, 150 overlap<br/>never across pages"]
        CHK --> EMB["Embed chunks<br/>EMBEDDING_MODEL"]
        EMB --> UPS[("Qdrant<br/>tenant, document, page, model")]
        UPS --> READY["Document status: ready"]
    end
    subgraph RET["Retrieval during a run"]
        INS["Researcher instruction"] --> QEMB["Embed the query"]
        QEMB --> SRCH["Search filtered by<br/>tenant and embedding model"]
        SRCH --> RECHK["Re-check the tenant<br/>drop documents not ready"]
        RECHK --> TOPK["Top passages labelled S1, S2, ..."]
        TOPK --> CITE["Answer cites the labels<br/>run.citations: document, page, excerpt"]
    end
    UPS -.-> SRCH
    EC[("Embedding cache")] -.-> EMB
    EC -.-> QEMB
```

- **Limits.** Uploads are capped at 20 MiB, documents at 500 pages and 5,000 chunks, and two documents are processed at a time. All of these limits are configurable.
- **Rejected files.** Password-protected PDFs and PDFs without a text layer (scans) fail with a clear reason.
- **Failed writes.** If storing vectors fails, the partial vectors are removed.
- **Changing the embedding model.** Searches filter on the embedding model, so after `EMBEDDING_MODEL` changes, old documents stop matching instead of returning wrong results. A model with a different vector size needs a new `QDRANT_COLLECTION`.

### Caching

- **Keys.** Cache keys are SHA-256 hashes of the tenant, the entry type and the whole request (all messages, tools, parameters and the model chain), so tenants never share entries.
- **What is never cached.**
  - Answers with tool calls, empty answers, and answers cut off by a token limit.
  - Answers the Guardian would block.
  - Invalid plans and invalid review verdicts. These are evicted so that they are never replayed.
- **Cache hits.** A cache hit makes no model call and records no usage or cost.
- **Cache failures.** A cache error, or an operation slower than `CACHE_TIMEOUT_SECONDS` (0.5 s by default), counts as a miss. The cache never fails a request.

### Retention

There is no automatic retention policy. Conversations and documents can be deleted through the API. Runs, audit events and usage records cannot be deleted through the API.

---

## Security

Security in startIN is enforced in code paths that are covered by tests. The controls below are verified in the repository. Known gaps are listed explicitly.

### Authentication and authorization

- Per-tenant API keys are hashed with SHA-256, can expire and can be revoked. They are managed only from the operator CLI.
- Every API route declares the permission it requires. A test (`tests/test_rbac_api.py`) fails if any route is missing one.
- Refused requests return `401` or `403`, are audited (`auth.failed`, `access.denied`) and are counted in the metrics.
- `AUTH_MODE=shared_key` lets any key holder name any tenant. It is refused when `ENVIRONMENT=production`, and the production Compose stack always sets `AUTH_MODE=api_keys`.

### Tenant isolation

- Runs, traces, conversations, documents, approvals and audit events are scoped to the authenticated tenant. Another tenant's data returns `404` or is not listed.
- Qdrant searches and deletes filter on the tenant, and the results are checked again.
- Tools can belong to a tenant (for example, the Slack tools belong to `SLACK_TENANT_ID`). Such tools are refused to, and hidden from, other tenants' runs.
- `RUNS_MAX_ACTIVE_PER_TENANT` keeps one tenant from using every run slot.
- An optional tenant permissions file (`TENANT_PERMISSIONS_PATH`) limits which agents and tools each tenant's runs may use. It narrows the per-agent grants and never widens them.

### Policy enforcement: Guardian

The Guardian is a rule-based checker that makes no model call, so a prompt cannot argue it out of a rule.

- **Objectives.** It refuses objectives that are too long or that match operator-defined patterns, before any model is called.
- **Outputs and data.** It drops task outputs, tool arguments, tool results and cited passages that contain credentials or private keys (AWS, GitHub, OpenAI, Anthropic, Slack and Google key formats) or blocked patterns.

### Human approval

- Write actions are held as approval requests by default. Only roles with `approvals:decide`, or the Slack users listed in `SLACK_APPROVER_IDS`, can decide them.
- Decisions are compare-and-set and audited. Requests expire after `TOOL_APPROVAL_TTL_SECONDS` (24 hours by default).

### Outbound network controls

| Path | Controls |
|---|---|
| **Browser agent** | `http` and `https` on default ports only. The host must be in the allowlist. Every resolved address must be public, so loopback, private, link-local and cloud metadata addresses are refused. At most 3 redirects are followed, each checked again. Only text and HTML are accepted, and the body size is capped. |
| **REST connectors** | Hosts must resolve to public addresses unless `allow_private_network` is set. Credentials are sent only over `https`. Redirects are not followed. Path parameters are percent-encoded, and `.` and `..` are refused. |
| **Slack** | Every inbound request must carry a valid signature less than five minutes old. Agents may act only in `SLACK_ALLOWED_CHANNELS`. Posted text is escaped, so it cannot trigger `@channel` or hide links, and link previews are disabled. |

### Code sandbox

`sandbox.run_python` runs agent-written code in a new container for every call, under gVisor (`runsc`). The container has:

- no network;
- a read-only root filesystem with a small in-memory `/tmp`;
- an unprivileged user, with all capabilities dropped and `no-new-privileges`;
- memory, CPU, process and time limits;
- capped code and output sizes.

The container receives none of the backend's environment, and its image is never pulled implicitly. An agent can use the tool only with an explicit grant.

### Secrets

- Every secret can be read from a file through `<NAME>_FILE`, which suits Docker and Kubernetes secrets. Setting both the variable and the file is an error.
- Known secret values, and anything that looks like a credential, are redacted from logs, including exception text.
- A tools file that contains something that looks like a credential is refused. Connectors name an environment variable instead.

### Rate limiting and execution boundaries

startIN does **not** yet implement request rate limiting (requests per time window). It enforces **concurrency and budget limits** instead:

- caps on runs in flight, overall and per tenant (`429` beyond them);
- a cap on concurrent document ingestions (`429` beyond it);
- a cap on concurrent sandbox runs;
- limits per task, per tool call and per run, covering time, token budget and number of tool calls.

### Auditability and observability

- **Audit log.** An append-only log in SQLite, also emitted as JSON lines on the `koreai.audit` logger. It records authentication failures, refusals, runs created, cancelled and resumed, limits hit, tool calls, approval decisions, document and conversation changes, and API key changes. Each event records the actor, tenant, outcome and request id. Objectives, tool arguments, results and document text are never stored in it.
- **Traces.** Every run records spans for planning, tasks, each LLM call (provider, model, attempt, fallback and tokens), tool calls, document searches and the review.
- **Metrics.** Prometheus metrics are protected by their own bearer token. Metric labels never contain tenant ids, run ids or user input.

### Hardening in the production stack

- The backend runs as an unprivileged user on a read-only filesystem, with `no-new-privileges`.
- The backend and the Control Center are published on `127.0.0.1` only, behind an operator-provided TLS reverse proxy.
- Redis requires a password and Qdrant requires an API key. Neither is exposed outside the stack's network.
- Secrets are mounted from files. Container logs are rotated.

### Known gaps

- The Browser agent checks addresses before connecting, so **DNS rebinding is not prevented**. The domain allowlist is the main control.
- PDF parsing is bounded but runs inside the backend process, not in the sandbox.
- Prompt injection is mitigated by prompts that tell agents to treat retrieved and tool data as data, and by the Guardian's pattern and credential checks. It is not eliminated.
- With the shared key, approval decisions record `shared-key`, which does not identify a person.
- Slack users are not mapped to API keys or roles.
- The sandbox time limits are not, on their own, a security boundary. Validate the host's Docker and gVisor installation independently.

---

## Project structure

```text
KoreAI/
├── backend/                    startIN backend (FastAPI, Python package koreai-backend)
│   ├── app/
│   │   ├── main.py             App factory, service wiring, lifespan (startup, draining, shutdown)
│   │   ├── api/                Routers (health, runs, audit, usage, conversations, knowledge,
│   │   │                       tools and approvals, Slack, metrics) and auth/RBAC dependencies
│   │   ├── core/               Settings, logging, SQLite, tenancy, outbound checks, cache,
│   │   │   │                   readiness and shutdown, backups
│   │   │   └── llm/            Provider adapters, router, circuit breakers, embeddings, pricing
│   │   ├── agents/             Agent interface, specialists, Researcher with retrieval,
│   │   │                       Browser, Reviewer, Guardian, registry
│   │   ├── orchestration/      Planner, plans, engine, run and task state
│   │   ├── knowledge/          PDF extraction, chunking, Qdrant store, ingestion, retrieval, citations
│   │   ├── memory/             Conversation memory and task memory (SQLite)
│   │   ├── tools/              Registry, tools file, permissions, executor, approvals,
│   │   │                       REST connectors, sandbox tool
│   │   ├── integrations/slack/ Slack client, tools, mentions, approval buttons, signatures
│   │   ├── security/           API keys, auth, RBAC, tenant permissions, audit, secrets,
│   │   │                       sandbox, operator CLI (python -m app.security)
│   │   └── observability/      Request middleware, traces, Prometheus metrics, usage ledger
│   ├── tests/                  pytest suite, including e2e tests against a real uvicorn server
│   ├── tools.example.json      Example tools file (connectors, grants, approval overrides)
│   ├── tenants.example.json    Example tenant permissions file
│   ├── Dockerfile              Backend image (non-root, health check)
│   └── pyproject.toml          Dependencies, Ruff and pytest configuration
├── frontend/                   startIN Control Center (Next.js 14)
│   └── src/
│       ├── app/                Routes: / (overview), /dashboard (prototype), /api/health
│       ├── features/status/    Backend health card and polling hook
│       ├── lib/                Config and API client
│       └── components/, hooks/, schemas/, store/   Shared shell and prototype dashboard code
├── infrastructure/
│   └── compose/                Development and production Compose stacks, env examples,
│                               config/ for tools.json and tenants.json, secrets/ (not committed),
│                               smoke tests run in CI
├── integrations/slack/         Slack app manifest and setup guide
├── docs/
│   ├── deployment.md           Production runbook
│   └── go-gateway-evaluation.md  Evaluation of the Go gateway prototype
├── prototypes/                 Earlier Python and Go prototypes, not used by the product
├── .github/workflows/          ci.yml (quality gates), release.yml (images on GHCR)
└── KoreAI_ Emblema.webp        Earlier brand asset, not part of the startIN identity
```

| Important file | Why it matters |
|---|---|
| `backend/app/main.py` | Shows exactly which services exist for a given configuration, and how they are connected. |
| `backend/app/api/deps.py` | Where authentication, tenant resolution and permission checks are enforced. |
| `backend/app/orchestration/engine.py` | The run engine: planning, dispatch, limits, retries, cancel and resume. |
| `backend/app/tools/executor.py` | The governance boundary for every tool call. |
| `backend/app/agents/guardian.py` | Policy and credential detection rules. |
| `backend/README.md` | Full backend reference: every setting, module and behaviour. |
| `docs/deployment.md` | Releasing, deploying, upgrading, rolling back, backing up and restoring. |
| `infrastructure/compose/docker-compose.prod.yml` | The production deployment definition. |

---

## Installation and setup

### Prerequisites

| Requirement | Needed for |
|---|---|
| Docker Engine with Docker Compose v2 | Running the full stack. The production stack needs Compose 2.24 or newer. |
| Python 3.11 or newer | Running the backend without Docker. |
| Node.js 20.19+, 22.13+ or 24+ | Running the Control Center without Docker (`engines` in `frontend/package.json`). |
| A model provider | Agent runs. Either a local Ollama server (available as an opt-in Compose profile) or an API key for OpenAI, Anthropic or Google. |
| Docker with the gVisor `runsc` runtime on the backend host | Only for the `sandbox.run_python` tool. |

### 1. Clone the repository

```bash
git clone https://github.com/kauand3v/KoreAI.git
cd KoreAI
```

### 2a. Start the full stack with Docker Compose

```bash
cp infrastructure/compose/.env.example infrastructure/compose/.env   # optional overrides
docker compose -f infrastructure/compose/docker-compose.yml up -d --build
docker compose -f infrastructure/compose/docker-compose.yml ps
```

| Service | Address | Role |
|---|---|---|
| Control Center | <http://localhost:3000> | Backend health overview |
| Backend | <http://localhost:8000/health>, docs at <http://localhost:8000/docs> | startIN API |
| Qdrant | <http://localhost:6333> | Document vectors (used with `KNOWLEDGE_ENABLED=true`) |
| Redis | `127.0.0.1:6379` | Cache (the development stack uses `CACHE_BACKEND=redis`) |
| PostgreSQL | `localhost:5432` | Started but not used by the backend yet |

For local models, add the Ollama profile and pull a chat model and the default embedding model:

```bash
docker compose -f infrastructure/compose/docker-compose.yml --profile ollama up -d
docker compose -f infrastructure/compose/docker-compose.yml exec ollama ollama pull llama3.1
docker compose -f infrastructure/compose/docker-compose.yml exec ollama ollama pull nomic-embed-text
```

Stop the stack with `down`, or with `down -v` to also delete its volumes.

### 2b. Or run the parts by hand

Backend:

```bash
cd backend
python -m venv .venv
source .venv/bin/activate             # Windows: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
uvicorn app.main:app --reload --port 8000
curl http://localhost:8000/health
```

```json
{"status": "ok", "service": "koreai-backend", "version": "0.1.0", "environment": "development", "timestamp": "..."}
```

Control Center, in another terminal:

```bash
cd frontend
npm ci
npm run dev        # http://localhost:3000; reads the backend from API_URL (default http://localhost:8000)
```

### 3. Configure

The backend reads environment variables, plus an optional `.env` file in the directory it is started from. With Compose, set values in `infrastructure/compose/.env`. Start from the essentials below. The complete reference follows, and every variable is also documented in [`backend/README.md`](backend/README.md#configuration).

**Feature switches**

| Variable | Purpose | Default |
|---|---|---|
| `RUNS_API_ENABLED` | Agent runs over HTTP, plus the audit, usage and Slack endpoints | `false` |
| `AUTH_MODE` | `shared_key` (development) or `api_keys` (per-tenant keys with roles) | `shared_key` |
| `RUNS_API_KEY` | Shared key for `shared_key` mode, at least 32 characters (`openssl rand -hex 32`) | none |
| `MEMORY_ENABLED` | Conversations and persistent task memory | `false` |
| `KNOWLEDGE_ENABLED` | Documents, search and retrieval (needs Qdrant and an embedding model) | `false` |
| `TOOLS_ENABLED` | Tools, approvals, Slack tools and the sandbox tool | `false` |
| `METRICS_ENABLED` / `METRICS_TOKEN` | `GET /metrics` and its bearer token (32+ characters) | `false` / none |

**Models**

| Variable | Purpose | Default |
|---|---|---|
| `DEFAULT_MODEL` | Primary model, written as `<provider>/<model>` | `ollama/llama3.1` |
| `FALLBACK_MODEL` | Comma-separated fallback models, tried in order | none |
| `MODEL_ROUTES` | Per-route model chains as JSON (`planner`, `reviewer`, `researcher`, `analyst`, `developer`, `creative`, `browser`) | none |
| `OLLAMA_BASE_URL` | Ollama server | `http://localhost:11434` |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `GOOGLE_API_KEY` | Enable each hosted provider | none |
| `EMBEDDING_MODEL` | Embedding model (`ollama/...` or `openai/...`) | `ollama/nomic-embed-text` |
| `LLM_PRICES` | Prices per million tokens, as JSON, for cost tracking (`{"openai/gpt-4o-mini": {"input": 0.15, "output": 0.6}}`) | none |

<details>
<summary><strong>Complete environment variable reference</strong></summary>

**Core**

| Variable | Purpose | Default |
|---|---|---|
| `ENVIRONMENT` | `development`, `test` or `production` | `development` |
| `LOG_LEVEL` | Python log level | `INFO` |
| `APP_NAME` / `SERVICE_NAME` | OpenAPI title / `service` field of `/health` | `KoreAI` / `koreai-backend` |
| `SQLITE_PATH` | SQLite database file | `data/koreai.db` |
| `SHUTDOWN_GRACE_SECONDS` | Time for runs and ingestion in progress to finish on shutdown | `20` |

**Model layer**

| Variable | Purpose | Default |
|---|---|---|
| `OPENAI_BASE_URL` | OpenAI or OpenAI-compatible endpoint | `https://api.openai.com/v1` |
| `ANTHROPIC_BASE_URL` / `ANTHROPIC_MAX_TOKENS` | Anthropic endpoint / answer length cap | `https://api.anthropic.com/v1` / `4096` |
| `GOOGLE_BASE_URL` | Gemini API endpoint | `https://generativelanguage.googleapis.com/v1beta` |
| `LLM_TIMEOUT_SECONDS` | Per-request timeout for every provider | `60` |
| `LLM_CIRCUIT_FAILURES` / `LLM_CIRCUIT_COOLDOWN_SECONDS` | Consecutive failures that open a breaker (`0` turns breakers off) / cooldown in seconds | `5` / `30` |
| `LLM_PRICE_CURRENCY` | Currency of `LLM_PRICES` | `USD` |

**Agent runtime**

| Variable | Purpose | Default |
|---|---|---|
| `MAX_PARALLEL_AGENTS` / `MAX_PLAN_TASKS` | Concurrent tasks / tasks per plan | `5` / `8` |
| `AGENT_TASK_TIMEOUT_SECONDS` | Time limit per task | `120` |
| `AGENT_TASK_RETRIES` / `AGENT_TASK_RETRY_BACKOFF_SECONDS` | Retries after provider outages / first wait in seconds, doubled each time | `1` / `2` |
| `REVIEW_RESULTS` | Run the Reviewer | `true` |
| `RUN_TIMEOUT_SECONDS` / `RUN_MAX_TOKENS` | Time limit / token budget per run | `600` / none |
| `TRACE_MAX_SPANS` | Trace spans kept per run | `500` |
| `GUARDIAN_MAX_OBJECTIVE_CHARS` | Longest objective accepted | `20000` |
| `GUARDIAN_BLOCKED_PATTERNS` | JSON list of regular expressions to block | none |
| `GUARDIAN_DETECT_SECRETS` | Block outputs that contain credentials | `true` |
| `BROWSER_ALLOWED_DOMAINS` | Domains the Browser agent may fetch (empty keeps it off) | none |
| `BROWSER_MAX_PAGES` / `BROWSER_MAX_BYTES` / `BROWSER_MAX_CHARS_PER_PAGE` / `BROWSER_TIMEOUT_SECONDS` | Browser limits | `3` / `1000000` / `20000` / `15` |

**API and security**

| Variable | Purpose | Default |
|---|---|---|
| `RUNS_API_MAX_ACTIVE` / `RUNS_MAX_ACTIVE_PER_TENANT` | Runs in flight, overall / per tenant | `10` / none |
| `TENANT_PERMISSIONS_PATH` | JSON file with the agents and tools each tenant may use | none (all allowed) |
| `<NAME>_FILE` | Read a secret from a file (`RUNS_API_KEY`, `METRICS_TOKEN`, provider keys, `REDIS_URL`, `QDRANT_API_KEY`, Slack secrets, connector credentials) | none |

**Knowledge and memory**

| Variable | Purpose | Default |
|---|---|---|
| `MEMORY_HISTORY_MESSAGES` / `MEMORY_HISTORY_MAX_CHARS` | Conversation context given to a run | `10` / `12000` |
| `QDRANT_URL` / `QDRANT_API_KEY` / `QDRANT_COLLECTION` / `QDRANT_TIMEOUT_SECONDS` | Qdrant connection | `http://localhost:6333` / none / `koreai_chunks` / `10` |
| `EMBEDDING_BATCH_SIZE` | Texts per embedding request | `32` |
| `KNOWLEDGE_CHUNK_SIZE` / `KNOWLEDGE_CHUNK_OVERLAP` | Chunk length / overlap, in characters | `1000` / `150` |
| `KNOWLEDGE_MAX_UPLOAD_BYTES` / `KNOWLEDGE_MAX_PAGES` / `KNOWLEDGE_MAX_CHUNKS` | Per-document limits | `20971520` / `500` / `5000` |
| `KNOWLEDGE_MAX_ACTIVE_INGESTIONS` | Documents processed at once | `2` |
| `KNOWLEDGE_TOP_K` / `KNOWLEDGE_MIN_SCORE` | Passages per query / lowest score kept | `5` / none |

**Tools, Slack and sandbox**

| Variable | Purpose | Default |
|---|---|---|
| `TOOLS_CONFIG_PATH` | Tools file | `tools.json` |
| `TOOL_TIMEOUT_SECONDS` / `TOOL_MAX_CALLS_PER_TASK` / `TOOL_MAX_RESULT_CHARS` | Tool limits | `30` / `5` / `8000` |
| `TOOL_APPROVAL_TTL_SECONDS` | Lifetime of an approval request | `86400` |
| `SLACK_BOT_TOKEN` / `SLACK_SIGNING_SECRET` | Slack credentials | none |
| `SLACK_ALLOWED_CHANNELS` | Channel ids (optionally `id:name`) the app may use | none |
| `SLACK_EVENTS_ENABLED` / `SLACK_TENANT_ID` | Mentions start runs / tenant of the workspace | `false` / none |
| `SLACK_APPROVALS_CHANNEL` / `SLACK_APPROVER_IDS` | Approval buttons / who may press them | none |
| `SLACK_TIMEOUT_SECONDS` | Slack Web API timeout | `10` |
| `SANDBOX_ENABLED` | Offer `sandbox.run_python` when tools are on (the development Compose stack sets `false`) | `true` |
| `SANDBOX_RUNTIME` / `SANDBOX_IMAGE` | Container runtime / image | `runsc` / `python:3.12-slim` |
| `SANDBOX_TIMEOUT_SECONDS` / `SANDBOX_MEMORY_MB` / `SANDBOX_CPUS` / `SANDBOX_PIDS_LIMIT` | Per-run limits | `10` / `256` / `1` / `64` |
| `SANDBOX_MAX_CODE_CHARS` / `SANDBOX_MAX_OUTPUT_CHARS` / `SANDBOX_MAX_CONCURRENT` | Code size / output size / concurrent runs | `20000` / `8000` / `2` |

**Cache**

| Variable | Purpose | Default |
|---|---|---|
| `CACHE_BACKEND` | `none`, `memory` or `redis` (the development Compose stack sets `redis`) | `none` |
| `REDIS_URL` | Redis connection, required with `redis` | none |
| `CACHE_KEY_PREFIX` / `CACHE_TIMEOUT_SECONDS` / `CACHE_MEMORY_MAX_ENTRIES` | Key prefix / operation timeout / in-memory size | `koreai` / `0.5` / `10000` |
| `LLM_CACHE_TTL_SECONDS` / `EMBEDDING_CACHE_TTL_SECONDS` | Chat answer cache (`0` = off) / embedding cache | `0` / `604800` |

**Control Center**

| Variable | Purpose | Default |
|---|---|---|
| `API_URL` | Backend base URL, read by the Next.js server at runtime | `http://localhost:8000` |
| `NEXT_PUBLIC_API_URL` | Fallback when `API_URL` is unset | none |

</details>

> **Development credentials.** The development stack ships PostgreSQL credentials `koreai`/`koreai` and a password-less Redis. They are for local use only. Do not commit `.env`, `connectors.env`, `config/tools.json`, `production.env` or anything in `infrastructure/compose/secrets/`.

---

## Usage

The examples below use the development Compose stack. Each example states the settings it needs in `infrastructure/compose/.env`. Restart the backend after changing them:

```bash
docker compose -f infrastructure/compose/docker-compose.yml up -d backend
```

### Run agents on an objective

Settings: `RUNS_API_ENABLED=true` and `RUNS_API_KEY=<32+ characters>`. You also need a reachable model: the Ollama profile, or a hosted key with `DEFAULT_MODEL` (for example `OPENAI_API_KEY` and `DEFAULT_MODEL=openai/gpt-4o-mini`).

```bash
H=(-H "X-API-Key: $RUNS_API_KEY" -H "X-Tenant-ID: acme")

curl -X POST localhost:8000/api/v1/runs "${H[@]}" -H 'Content-Type: application/json' \
  -d '{"objective": "Compare fixed-price and time-and-materials contracts for a six-month project."}'
# 202 {"id": "<run id>", "status": "planning", ...}

curl localhost:8000/api/v1/runs/<run id> "${H[@]}"           # poll until completed, failed or cancelled
curl localhost:8000/api/v1/runs/<run id>/trace "${H[@]}"     # planning, tasks, model calls, review

curl -X POST localhost:8000/api/v1/runs "${H[@]}" -H 'Content-Type: application/json' \
  -d '{"objective": "Explain this stack trace: ...", "agent": "developer"}'   # single agent, no planning
```

### Use per-tenant keys and roles

Settings: `RUNS_API_ENABLED=true` and `AUTH_MODE=api_keys`. Create keys inside the backend container. Each key is printed once.

```bash
docker compose -f infrastructure/compose/docker-compose.yml exec backend \
  python -m app.security keys create --tenant acme --name "ops admin" --role admin

H=(-H "Authorization: Bearer <the key>")                      # the tenant comes from the key
curl "localhost:8000/api/v1/audit?limit=20" "${H[@]}"           # who did what (admin)
curl "localhost:8000/api/v1/usage?group_by=day" "${H[@]}"       # tokens and cost (admin)
curl -X POST localhost:8000/api/v1/runs/<run id>/cancel "${H[@]}"
curl -X POST localhost:8000/api/v1/runs/<run id>/resume "${H[@]}"
```

### Ask questions about a PDF, with citations

Settings: the runs API, `MEMORY_ENABLED=true`, `KNOWLEDGE_ENABLED=true`, and an embedding model. Either pull `nomic-embed-text` into Ollama, or set `EMBEDDING_MODEL=openai/text-embedding-3-small` with `OPENAI_API_KEY`.

```bash
H=(-H "X-API-Key: $RUNS_API_KEY" -H "X-Tenant-ID: acme")

curl -X POST "localhost:8000/api/v1/knowledge/documents?filename=notice.pdf" "${H[@]}" \
  -H "Content-Type: application/pdf" --data-binary @notice.pdf     # 202, then poll until "ready"

curl -X POST localhost:8000/api/v1/conversations "${H[@]}"         # 201 {"id": "<conversation id>"}
curl -X POST localhost:8000/api/v1/runs "${H[@]}" -H 'Content-Type: application/json' \
  -d '{"objective": "What is the submission deadline?", "conversation_id": "<conversation id>"}'
curl -X POST localhost:8000/api/v1/runs "${H[@]}" -H 'Content-Type: application/json' \
  -d '{"objective": "And the guarantee required?", "conversation_id": "<conversation id>"}'
```

The finished run's `output` cites passages as `[S1]`, and `citations` gives the document, page and excerpt of each one.

### Let agents use tools, with human approval

Settings: the runs API and `TOOLS_ENABLED=true`. Then declare your connectors and grants, and provide their credentials:

```bash
cp backend/tools.example.json infrastructure/compose/config/tools.json                   # base URL, operations, grants
cp infrastructure/compose/connectors.env.example infrastructure/compose/connectors.env   # e.g. CRM_API_TOKEN=...

curl localhost:8000/api/v1/tools "${H[@]}"                                        # what each agent may call
curl -X POST localhost:8000/api/v1/runs "${H[@]}" -H 'Content-Type: application/json' \
  -d '{"objective": "Add a note to the Acme contact: proposal sent today"}'
curl "localhost:8000/api/v1/approvals?status=pending" "${H[@]}"                   # the held write action
curl -X POST localhost:8000/api/v1/approvals/<approval id>/approve "${H[@]}"      # executes it once
```

To use Slack mentions, Slack tools and approval buttons, follow [`integrations/slack/README.md`](integrations/slack/README.md).

### Monitor and operate

```bash
# Prometheus metrics (METRICS_ENABLED=true, METRICS_TOKEN=<32+ characters>)
curl localhost:8000/metrics -H "Authorization: Bearer $METRICS_TOKEN"

# Readiness for load balancers and orchestrators
curl localhost:8000/ready
# {"status": "ready", "checks": {"database": "ok", "cache": "ok"}, "timestamp": "..."}

# Online backup of the SQLite database while the backend runs
docker compose -f infrastructure/compose/docker-compose.yml exec backend \
  python -m app.core.backup /data/backup-$(date +%F).db
```

### Embed the runtime in Python

```python
from app.core.llm import LLMSettings, build_router
from app.orchestration import OrchestrationSettings, build_orchestrator

router = build_router(LLMSettings.from_env())
orchestrator = build_orchestrator(router, OrchestrationSettings.from_env())

run = await orchestrator.run("Summarise the risks in this notice: ...")              # planned, multi-agent
run = await orchestrator.run("Explain this stack trace: ...", agent="developer")     # single agent
print(run.status, run.output, run.review.verdict if run.review else None)
```

---

## Testing and quality

### Commands

Backend, from `backend/`:

```bash
pytest
ruff check .
ruff format --check .
```

The Qdrant and Redis integration tests run when a live service is available:

```bash
QDRANT_TEST_URL=http://localhost:6333 pytest tests/knowledge/test_qdrant_integration.py
REDIS_TEST_URL=redis://localhost:6379/0 pytest tests/cache/test_redis_integration.py
```

Frontend, from `frontend/`:

```bash
npm run lint
npm run typecheck
npm test
npm run build
```

### What the tests cover

- **Unit and component tests.** Each backend package has its own suite (`tests/llm`, `runtime`, `knowledge`, `memory`, `tools`, `integrations`, `security`, `observability`, `cache`).
  - No test calls a model provider, Slack or a real connector.
  - Provider APIs, HTTP and DNS are mocked.
  - LLMs are scripted, clocks are faked, and Docker is replaced by a fake process.
- **API tests.** Authentication, roles (including a check that every route declares a permission), tenant isolation, runs, knowledge, tools and readiness.
- **End-to-end tests.** `tests/e2e/test_server.py` runs the real server under uvicorn with the production wiring, keys created through the CLI, a fake Ollama server and a fake CRM over HTTP. It covers:
  - a planned run that makes a tool call, which is held for approval and then approved;
  - cost, trace, audit and metrics;
  - a retried provider outage;
  - cancel and resume.
- **Stack smoke tests.**
  - `infrastructure/compose/smoke-test.sh` starts the development stack and checks health, readiness, authentication and roles over HTTP.
  - `infrastructure/compose/prod-smoke-test.sh` starts the production stack and checks readiness, credentials on Redis and Qdrant, backup and restore, operator commands on the read-only filesystem, and graceful stop.

### Continuous integration

```mermaid
flowchart LR
    EV["Pull request<br/>or push to main"] --> BE["backend job<br/>Python 3.11 and 3.12<br/>ruff, ruff format, pytest<br/>with live Qdrant and Redis"]
    EV --> FE["frontend job<br/>lint, typecheck,<br/>vitest, next build"]
    EV --> CO["compose job<br/>validate both compose files<br/>build images<br/>dev and prod smoke tests"]
    TAG["Tag vX.Y.Z"] --> REL["release workflow<br/>full CI first, then backend and<br/>frontend images to GHCR<br/>with SBOM and provenance"]
```

### Current verified status

Verified for this revision of the README, at commit `a9eba02` on `main`:

| Check | Result |
|---|---|
| GitHub Actions CI on `main` | Passing (latest run on `a9eba02`) |
| Backend test suite (local run) | 918 passed, 3 skipped. The skipped tests are the Qdrant and Redis integration tests, which need live services and run in CI. |
| Backend lint and format (Ruff) | Clean |
| Frontend lint, typecheck, tests (local run) | Clean, clean, 26 of 26 tests passed |

---

## Deployment

### Supported approach

startIN is deployed as containers with **Docker Compose** on a single host:

| Piece | Source |
|---|---|
| Backend image | `ghcr.io/kauand3v/koreai-backend:<version>`, built by `release.yml` |
| Control Center image | `ghcr.io/kauand3v/koreai-frontend:<version>`, built by `release.yml` |
| Stack definition | `infrastructure/compose/docker-compose.prod.yml` (Redis cache included; Qdrant with `--profile knowledge`) |
| Settings | `production.env`, created from `production.env.example` |
| Secrets | One file per secret, in `KOREAI_SECRETS_DIR` (see `infrastructure/compose/secrets/README.md`) |
| Runbook | [docs/deployment.md](docs/deployment.md) |

```mermaid
flowchart LR
    U["Users and API clients"] --> RP["Reverse proxy with TLS<br/>provided by the operator"]
    subgraph HOST["Server: docker-compose.prod.yml"]
        BE["backend<br/>127.0.0.1:8000<br/>read-only filesystem, non-root"]
        FE["Control Center<br/>127.0.0.1:3000"]
        RD[("Redis<br/>password, no persistence")]
        QD[("Qdrant<br/>API key, knowledge profile")]
        VOL[("backend_data volume<br/>/data/koreai.db")]
        SEC["Secret files<br/>mounted read-only"]
    end
    RP --> BE
    RP --> FE
    FE --> BE
    BE --> RD
    BE --> QD
    BE --> VOL
    SEC -.-> BE
    BE --> LLM["Hosted model providers<br/>or a self-hosted Ollama"]
```

```bash
cd infrastructure/compose
cp production.env.example production.env          # then edit
export KOREAI_SECRETS_DIR=/etc/koreai/secrets      # one file per secret
export KOREAI_VERSION=<released version>
docker compose -f docker-compose.prod.yml up -d --wait
docker compose -f docker-compose.prod.yml exec backend \
  python -m app.security keys create --tenant acme --name "ops admin" --role admin
```

The production stack always sets `ENVIRONMENT=production`, `AUTH_MODE=api_keys`, the SQLite path on the data volume, and the Redis cache, regardless of `production.env`. `--wait` returns once the backend answers `GET /ready`.

### Verified vs. recommended

| Verified in this repository | Status |
|---|---|
| Production stack starts from images built in CI, with secrets in files, Redis and Qdrant behind credentials, readiness gating, backup and restore, and graceful stop | Exercised by `prod-smoke-test.sh` on every CI run |
| Release workflow: tag, then full CI, then versioned images with SBOM and provenance on GHCR | Defined in `release.yml`. **Not yet exercised: no version tag has been pushed.** |
| Upgrade, rollback, backup, restore and secret rotation procedures | Documented in `docs/deployment.md`. Backup and restore are exercised by the production smoke test. |

| Recommended or required of the operator | Notes |
|---|---|
| A TLS-terminating reverse proxy | Required. The stack listens on `127.0.0.1` only. |
| Access to the GHCR images | New packages are private. Make them public, or log the server in with `read:packages`. |
| A reachable model provider | The production stack does not run Ollama. Use hosted keys or point `OLLAMA_BASE_URL` at your own server. |
| Off-host backups and Qdrant snapshots | `python -m app.core.backup` writes the SQLite copy. Copying it off the server is the operator's task. |
| Prometheus scraping of `/metrics` | No dashboards are shipped. |
| A gVisor-prepared host for the sandbox tool | The backend container has no Docker CLI, so the sandbox is unavailable inside the Compose stacks. |

### Infrastructure requirements and scaling

- Docker Engine with Docker Compose 2.24 or newer.
- No CPU or memory sizing has been benchmarked for the platform.
- **Run one backend container per SQLite database.** Run state, cancellation, recovery and metrics live in the process. Scale up within one container with `RUNS_API_MAX_ACTIVE`, `RUNS_MAX_ACTIVE_PER_TENANT` and `MAX_PARALLEL_AGENTS`. Running several replicas requires PostgreSQL persistence, which is planned.
- No Kubernetes manifests or Helm charts are provided. Every secret can be read from a file, which is compatible with Kubernetes secrets.

---

## Roadmap

startIN is built in phases. Each phase is delivered through reviewed pull requests with tests.

| Phase | Theme | Status |
|---|---|---|
| **1** | Foundation: Python packaging, FastAPI app, model provider abstraction, CI, initial Control Center | **Complete**. Consolidation of the legacy `prototypes/` code remains open. |
| **2** | Agent runtime: planning, orchestration, execution state, Reviewer, Guardian, Browser agent | **Complete** |
| **3** | Knowledge and memory: PDF ingestion, chunking, Qdrant, RAG, citations, conversation and task memory, tenant isolation | **Complete**. Graph RAG and episodic memory are planned. |
| **4** | Tools and integrations: tool registry, REST connectors, Slack, permissions, approval flows | **Complete**. Marketplace and third-party agent integrations are planned. |
| **5** | Security and observability: API keys, RBAC, tenant permissions, secrets, execution limits, audit, traces, metrics, sandbox, cost tracking, recovery | **Complete** |
| **6** | Enterprise infrastructure: Anthropic and Google adapters, model routes and fallback, circuit breakers, Redis cache, readiness, graceful shutdown, backups, release workflow, production stack, Go gateway evaluation | **Complete** |
| **7** | Multimodal capabilities | **In progress**. Foundation only, with no user-facing multimodal feature yet. |

### Phase 7: multimodal capabilities

Phase 7 is delivered in stages, in this order. Each stage has its own acceptance criteria and regression tests, and starts only after the previous one is reviewed and approved.

| Stage | Scope | Status |
|---|---|---|
| **7.0 Multimodal foundation** | Internal multimodal contracts and abstractions, provider interfaces and configuration, input validation and error handling, integration with the orchestration engine, compatibility with memory, governance and security, regression tests | **In progress** on a feature branch. Not merged. |
| **Voice** | Audio upload and transcription through a REST upload API. Uploaded audio is processed temporarily and not retained by default. Transcripts are not persisted in run history until a retention and deletion policy exists. Real-time voice and live streaming are out of scope. | Planned |
| **Images** | Image input and understanding | Planned |
| **Documents** | Document ingestion and understanding beyond the current PDF text layer | Planned |
| **Multimodal workflows** | Integration of multimodal input with agents, tools, memory and orchestration | Planned |

### Planned beyond Phase 7

- **Scale.** PostgreSQL persistence, multiple backend replicas, and run coordination outside the process.
- **Access.** Request rate limiting, an API gateway, streaming responses and a WebSocket interface.
- **Identity.** User accounts and single sign-on, custom roles, key management over HTTP, and cost budgets.
- **Knowledge.** OCR, more document formats, Graph RAG, episodic memory, and retention policies.
- **Ecosystem.** Database tools, vendor-specific connectors, a marketplace for agents and tools, and third-party agent integrations.
- **Product surface.** Control Center screens for runs, documents, approvals and usage. JavaScript rendering for the Browser agent. Trace export through OpenTelemetry.

Planned items are not commitments to dates. Nothing in this list should be read as available until it is merged and tested.

---

## Limitations

### Architectural

- **Single process per database.** Run state, cancellation, recovery, circuit breakers and metrics live in one backend process. Horizontal scaling requires PostgreSQL persistence, which is planned.
- **SQLite as the system of record.** It is suitable for one writer process and moderate load. PostgreSQL appears in the development stack but is not used.
- **Polling, not streaming.** Clients poll runs. There is no streaming and no WebSocket interface.
- **Approvals do not resume runs.** A run finishes and reports the held action. The approval carries the outcome of the action, and the run does not continue.
- **Runs cannot be deleted** through the API, and there is no retention policy.

### Technical

- **Knowledge.** Only PDF documents with a text layer are supported. There is no OCR and no other format. Changing to an embedding model with a different vector size requires a new Qdrant collection.
- **Browser agent.** No JavaScript rendering. DNS rebinding is not prevented.
- **Connectors.** Only generic declared REST connectors are available. There are no vendor-specific connectors or database tools.
- **Sandbox.** It needs a host with Docker and gVisor, and it is unavailable inside the Compose stacks.
- **Identity.** There are four fixed roles, no user accounts, no SSO, and no HTTP key management. Slack users are not mapped to roles.
- **Cost.** Cost is tracked but not capped. There are no built-in model prices.
- **Prompt injection.** It is mitigated by prompting and Guardian rules, not eliminated.

### Operational

- **No published release yet.** The release workflow exists, but no version tag has been pushed.
- **Control Center scope.** It shows backend health only. `/dashboard` is a simulated prototype.
- **Monitoring.** Prometheus metrics are exposed, but no dashboards or alert rules are shipped, and there is no trace exporter.
- **Sizing.** No capacity or performance benchmarks of the platform have been published.
- **Deployment target.** Single-host Docker Compose is the only supported target. No Kubernetes manifests are provided.

---

## Further documentation

| Document | Contents |
|---|---|
| [`backend/README.md`](backend/README.md) | Complete backend reference: configuration, modules, agent runtime, knowledge, tools, security, Phase 6 infrastructure |
| [`frontend/README.md`](frontend/README.md) | Control Center scope, configuration and scripts |
| [`infrastructure/README.md`](infrastructure/README.md) | Development and production Compose stacks |
| [`docs/deployment.md`](docs/deployment.md) | Production runbook: release, deploy, upgrade, roll back, back up, restore, rotate secrets, monitor, scale |
| [`docs/go-gateway-evaluation.md`](docs/go-gateway-evaluation.md) | Evaluation of the Go gateway prototype and the decision not to adopt it for now |
| [`integrations/slack/README.md`](integrations/slack/README.md) | Slack app setup and security notes |
| [`prototypes/README.md`](prototypes/README.md) | Earlier prototypes kept for reference |

<div align="center">

**startIN**: AI that is put to work, under control.

</div>
