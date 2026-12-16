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

> The diagram above describes the intended platform architecture. It is **not implemented yet**: today the repository contains a FastAPI backend skeleton with a model provider abstraction, an initial Control Center, and experimental prototypes (see [Current Features](#current-features) and [Development Status](#development-status)). The target platform additionally introduces a dedicated Control Center, Slack integration, an explicit Reviewer stage, and a consolidated FastAPI backend — see the roadmap and target structure below.

## Current Features

> This section lists only functionality that is implemented and covered by tests. Anything else in this document is planned.

### Backend (`backend/`)

- Python package `koreai-backend` (`backend/pyproject.toml`, Python 3.11+), installable with `pip install -e ".[dev]"`.
- FastAPI application built by an app factory (`app.main:create_app`, instance `app.main:app`).
- `GET /health` liveness endpoint returning service name, version, environment and timestamp.
- Settings loaded from environment variables and an optional `.env` file (Pydantic Settings).
- Request timing middleware: logs each request and returns its duration in the `X-Process-Time-Ms` header.
- Package layout from the target structure (`api`, `core`, `agents`, `orchestration`, `knowledge`, `memory`, `tools`, `integrations`, `security`, `observability`). Packages for later phases are documented placeholders with no functionality.
- Smoke tests with `pytest` for the health endpoint, settings and package layout.
- Model provider abstraction (`app/core/llm/`): `LLMProvider` interface, Ollama and OpenAI (Chat Completions) adapters, model selection by `<provider>/<model>`, ordered fallback on outages, timeouts, rate limits and auth errors, and per-call logging of model, latency and token counts. It is not exposed through an HTTP endpoint yet.

### Agent runtime (`backend/app/agents/`, `backend/app/orchestration/`)

- Agent execution interface: `Agent.run(AgentTask) -> AgentResult`, and `LLMAgent`, which completes a task with one LLM call through the model router.
- Built-in Researcher, Analyst, Developer and Creative agents. They have no tools, retrieval or code execution yet and their prompts say so.
- Task planning: the Planner asks the LLM for a JSON plan (tasks, agents, dependencies), validates it (known agents, unique ids, no missing or circular dependencies, task limit) and asks once more if it is invalid.
- Orchestration engine: single-agent execution (one named agent, no planning) and multi-agent execution of a plan, where independent tasks run concurrently up to `MAX_PARALLEL_AGENTS`, each task gets the outputs of the tasks it depends on, and each task has a time limit.
- Execution state: runs and tasks move through checked status transitions (planning, running, reviewing, completed, failed; pending, running, succeeded, failed, skipped) with timestamps, outputs, errors and token usage, kept in an in-memory store.
- Result verification: the Reviewer agent checks the final result against the objective and returns a structured verdict (approved, summary, issues).
- Guardian agent: rule-based policy and security checks, with no LLM call. It blocks objectives over a length limit or matching operator-defined patterns before any model is called, and drops task outputs that contain credentials or private keys (or blocked patterns) before they are passed to other agents, stored or returned.
- Browser agent: fetches the web pages named in its task (static HTML and plain text, no JavaScript) and extracts the requested data with the LLM. Off unless `BROWSER_ALLOWED_DOMAINS` lists domains; private and loopback addresses, other ports, non-text content, oversized pages and unchecked redirects are refused.
- HTTP access to runs (`POST /api/v1/runs`, `GET /api/v1/runs`, `GET /api/v1/runs/{id}`): runs start in the background and are polled. **Off by default.** When enabled it requires a shared API key and caps the runs in flight; it is not user authentication (Phase 5), and every run spends LLM tokens.
- Tests mock the LLM, HTTP and DNS and make no network calls.

### Control Center (`frontend/`)

- Next.js + React + TypeScript + TailwindCSS app.
- Overview page that polls the backend health and shows Healthy, Degraded or Unreachable, with version, environment and latency.
- Server-side `/api/health` route that calls the backend, so the browser never calls it directly.
- The earlier experimental dashboard is kept at `/dashboard` with simulated data; it is not connected to the backend.
- Tests with Vitest and Testing Library.

### Infrastructure and CI

- Dockerfiles for the backend and the Control Center (non-root, with health checks).
- Docker Compose stack in `infrastructure/compose/`: backend, Control Center, Qdrant, Postgres, and Ollama as an opt-in profile.
- GitHub Actions workflow: backend lint (ruff) and tests (pytest, Python 3.11 and 3.12), frontend lint, typecheck, tests and build, compose validation and image builds.

### Not implemented yet

User authentication for the runs API, JavaScript rendering in the Browser agent, memory, retrieval, tool registry, sandboxed code execution, authentication, rate limiting, the API gateway and the WebSocket interface are **planned**, not implemented. See the [Roadmap](#roadmap).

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

> This table describes the target stack. In use today: Python 3.11+, FastAPI, Pydantic and pytest in `backend/`. Everything else is planned or exists only in prototypes. Technology choices will evolve as implementation and performance requirements become clearer. Planned additions include SQLite as an initial persistence layer, Ollama for local model execution, and an optional Go gateway.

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

What runs today: the FastAPI backend (`/health` and the model provider abstraction) and the Control Center, a status page that shows the backend health. The fastest way to start both is Docker Compose; you can also run each part by hand.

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
| Qdrant | <http://localhost:6333> (started, not used by the backend yet) |
| Postgres | `localhost:5432` (started, not used by the backend yet) |

To run local models, add the Ollama service with `--profile ollama` and pull a model:

```bash
docker compose -f infrastructure/compose/docker-compose.yml --profile ollama up -d
docker compose -f infrastructure/compose/docker-compose.yml exec ollama ollama pull llama3.1
```

Stop with `down`, or `down -v` to also delete the volumes. See [`infrastructure/README.md`](infrastructure/README.md).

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

Used by the Control Center (`frontend/`):

| Variable | Purpose | Default |
|---|---|---|
| `API_URL` | Backend base URL, read by the Next.js server at runtime | `http://localhost:8000` |

Planned (not read by any code yet):

| Variable | Purpose | Default |
|---|---|---|
| `ANTHROPIC_API_KEY` | Anthropic provider credentials | None |
| `GOOGLE_API_KEY` | Google provider credentials | None |
| `DATABASE_URL` | Database connection | Local development configuration |
| `REDIS_URL` | Redis connection | `redis://localhost:6379` |
| `QDRANT_URL` | Qdrant connection | `http://localhost:6333` |
| `SANDBOX_ENABLED` | Enable sandbox execution | `true` |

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

- [ ] Implement document ingestion.
- [ ] Implement PDF text extraction.
- [ ] Implement document chunking.
- [ ] Integrate Qdrant.
- [ ] Implement RAG retrieval.
- [ ] Add document citations.
- [ ] Implement conversation and task memory.
- [ ] Add tenant-aware knowledge isolation.
- [ ] Graph RAG and relationship-aware retrieval.
- [ ] Episodic memory for long-term contextual recall.

### Phase 4 — Tools and Integrations

- [ ] Implement a controlled tool registry.
- [ ] Implement REST API tools.
- [ ] Develop Slack integration.
- [ ] Add external business application connectors.
- [ ] Implement tool permissions and approval flows.
- [ ] Marketplace for custom agents and tools.
- [ ] Third-party agent integrations.

### Phase 5 — Security and Observability

- [ ] Implement authentication and authorization.
- [ ] Implement tenant isolation.
- [ ] Add secure secret management.
- [ ] Add execution boundaries.
- [ ] Implement audit logging.
- [ ] Add execution traces and metrics.
- [ ] Introduce isolated code execution where needed.
- [ ] Role-based access control (RBAC).
- [ ] Tenant-level tool and agent permissions.
- [ ] Token consumption and cost tracking.
- [ ] Expanded automated and end-to-end testing.
- [ ] Improved failure recovery and execution controls.

### Phase 6 — Enterprise Infrastructure

- [ ] Expand provider routing.
- [ ] Implement model fallback.
- [ ] Introduce distributed caching.
- [ ] Evaluate the Go gateway.
- [ ] Improve scalability and reliability.
- [ ] Prepare enterprise deployment workflows.

### Phase 7 — Multimodal Capabilities

- [ ] Voice input and output.
- [ ] Image and document understanding.
- [ ] Multimodal agent workflows.

## Project Structure

The current repository organization:

```text
KoreAI/
├── backend/            # FastAPI backend (FastAPI app, LLM layer, agent runtime; see backend/README.md)
│   ├── app/            # api, core, observability, agents, orchestration + placeholders for later phases
│   ├── tests/          # pytest smoke tests
│   └── pyproject.toml
├── frontend/           # Control Center (Next.js); /dashboard keeps the earlier prototype
├── infrastructure/
│   └── compose/        # docker-compose.yml: backend, frontend, Qdrant, Postgres, optional Ollama
├── prototypes/         # Experimental prototypes, not wired into the backend
│   ├── kore-ai/        # proxy, .kore policy parser, Go proxy, Guardian security modules
│   └── docker/         # early Docker/Redis files
├── .github/
│   └── workflows/      # ci.yml: lint, tests, builds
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
| `prototypes/kore-ai/proxy/` (FastAPI) | Runs; health endpoint and request logging superseded by `backend/`. | Tenant header check to be revisited with authentication (Phase 5). |
| `prototypes/kore-ai/kore-ai/security/*.py` | Tenant registry and Guardian policy validator, self-contained. | Candidates for `backend/app/security/` in Phase 5. |
| `prototypes/kore-ai/kore-ai/kore-ai/parser/` | `.kore` route-policy lexer/parser; `lexer.py` has indentation errors and does not import. | Not in the KoreAI.txt roadmap; kept for reference only. |
| `prototypes/kore-ai/kore-ai/engine.py`, `interface/` | Import modules that do not exist (`kore_ai.*`, `engine.*`). | Not runnable; kept for reference only. |
| `prototypes/kore-ai/**/*.go` | Go proxy, cache, circuit breaker, security middleware. | Input for the optional Go gateway evaluation (Phase 6). |
| `prototypes/kore-ai/tests/test.py` | Imports a missing `engine` package; does not run. | Superseded by `backend/tests/`. |
| `prototypes/docker/` | `redis.conf` contains Compose YAML; `grafana-dashboard.json` is an editor error dump. | To be replaced by `infrastructure/`. |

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

## Contributing

Contributions, bug reports, and feature proposals are welcome.

For larger changes, please open an issue before submitting a pull request so the proposed implementation can be discussed.

## License

KoreAI is released under the [MIT License](LICENSE).
