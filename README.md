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

> The diagram above reflects the current implementation. The target platform architecture additionally introduces a dedicated Control Center, Slack integration, an explicit Reviewer stage, and a consolidated FastAPI backend — see the roadmap and target structure below.

## Current Features

> This section should contain only functionality merged into the `main` branch.

### Agent Orchestration

- Role-based agents built on an abstract `BaseAgent`.
- Researcher, Coder, Analyst, and Creative agent roles.
- Custom agents through subclassing.
- Per-agent system prompts and tool permissions.
- Task planning and dispatching.
- Concurrent agent execution using `asyncio`.

### Memory and Retrieval

- Short-term conversation memory with TTL.
- User facts stored in Redis.
- Document retrieval through Qdrant embeddings.
- Tenant-scoped retrieval using payload filtering.

### Tool Integration

- Centralized tool registry.
- Python function registration through a `@tool` decorator.
- JSON Schema tool definitions.
- REST endpoint integration.
- Read-only SQL tool support.

### Code Execution

- Sandboxed code execution.
- Execution time limits.
- Resource constraints.

### LLM Integration

- Multi-provider LLM abstraction.
- Configurable default model.
- Fallback model configuration.
- Centralized provider integration.

### API and Access Control

- Node.js and TypeScript API Gateway.
- JWT authentication.
- Rate limiting.
- REST API.
- WebSocket interface.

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

> Technology choices will evolve as implementation and performance requirements become clearer. Planned additions include FastAPI, SQLite as an initial persistence layer, Ollama for local model execution, and an optional Go gateway.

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

### Prerequisites

- Docker and Docker Compose.
- Python 3.11 or newer.
- Node.js 20 or newer.
- At least one supported LLM provider API key.

### 1. Clone the repository

```bash
git clone https://github.com/kauand3v/KoreAI.git
cd KoreAI
```

### 2. Configure environment variables

Linux and macOS:

```bash
cp .env.example .env
```

Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and configure your provider credentials and service settings.

### 3. Start the infrastructure

```bash
docker compose -f infrastructure/docker-compose.dev.yml up -d
```

Check service status:

```bash
docker compose -f infrastructure/docker-compose.dev.yml ps
```

### 4. Start the Python orchestration core

Open a new terminal from the repository root:

```bash
cd core

python -m venv venv
```

Activate the environment.

Linux and macOS:

```bash
source venv/bin/activate
```

Windows PowerShell:

```powershell
.\venv\Scripts\Activate.ps1
```

Install dependencies and start the core:

```bash
pip install -r requirements.txt
python main.py
```

### 5. Start the API Gateway

Open another terminal from the repository root:

```bash
cd api
npm install
npm run dev
```

### 6. Start the Web UI (optional)

Open another terminal from the repository root:

```bash
cd web
npm install
npm run dev
```

The web application should be accessible at:

```text
http://localhost:3000
```

### 7. Send a test request

Once the services are running and you have a valid JWT:

```bash
curl -X POST http://localhost:3001/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_JWT" \
  -d '{"message": "Summarize the key points of our Q2 report.", "stream": false}'
```

### 8. Stop the infrastructure

Stop the containers while preserving their volumes:

```bash
docker compose -f infrastructure/docker-compose.dev.yml down
```

Stop the containers and remove their volumes:

```bash
docker compose -f infrastructure/docker-compose.dev.yml down -v
```

## Environment Variables

| Variable | Purpose | Default |
|---|---|---|
| `OPENAI_API_KEY` | OpenAI provider credentials | None |
| `ANTHROPIC_API_KEY` | Anthropic provider credentials | None |
| `GOOGLE_API_KEY` | Google provider credentials | None |
| `DEFAULT_MODEL` | Default LLM selection | Configurable |
| `FALLBACK_MODEL` | Fallback LLM selection | Configurable |
| `DATABASE_URL` | PostgreSQL connection | Local development configuration |
| `REDIS_URL` | Redis connection | `redis://localhost:6379` |
| `QDRANT_URL` | Qdrant connection | `http://localhost:6333` |
| `MAX_PARALLEL_AGENTS` | Maximum concurrent agents | `5` |
| `SANDBOX_ENABLED` | Enable sandbox execution | `true` |

**Security note:** development credentials and default database passwords must never be reused in production. Configure secrets, database access, network restrictions, and sandbox isolation according to the deployment environment.

## Roadmap

KoreAI is being developed incrementally. The following capabilities are planned and should not be considered implemented until merged and tested.

### Phase 1 — Foundation

- [ ] Consolidate repository architecture.
- [ ] Establish Python packaging and backend structure.
- [ ] Implement FastAPI application.
- [ ] Implement model provider abstraction.
- [ ] Establish automated testing and CI.
- [ ] Create the initial Control Center.

### Phase 2 — Agent Runtime

- [ ] Implement the agent execution interface.
- [ ] Implement task planning.
- [ ] Implement the orchestration engine.
- [ ] Implement single-agent execution.
- [ ] Implement multi-agent task coordination.
- [ ] Add execution state management.
- [ ] Implement result verification.
- [ ] Browser agent for dynamic data extraction.
- [ ] Reviewer agent for response validation.
- [ ] Guardian agent for policy and security checks.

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
├── api/                # Node.js + TypeScript API Gateway
├── core/               # Python orchestration engine
│   ├── agents/         # Specialized agents
│   ├── memory/         # Memory and retrieval
│   ├── tools/          # Tool registry and integrations
│   └── ...
├── web/                # Next.js frontend
├── infrastructure/     # Docker Compose and deployment files
├── docs/               # Project documentation
├── .env.example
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

KoreAI is currently in pre-alpha development. The repository contains experimental implementations and architectural prototypes across Python, Go, and TypeScript. The target architecture described in this document is not yet fully implemented or integrated.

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
