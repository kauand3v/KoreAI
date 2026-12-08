# KoreAI

<p align="center">
  <img src="./KoreAI_%20Emblema.webp" alt="KoreAI Banner" width="100%" />
</p>


**A multi-agent orchestration platform for LLM-powered applications. Plan tasks, coordinate specialized agents, manage memory, connect tools, and execute code in isolated environments through a unified API.**

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![Node.js](https://img.shields.io/badge/Node.js-20+-339933?logo=nodedotjs&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

---

## Overview

KoreAI is a modular orchestration platform designed to coordinate multiple AI agents, LLM providers, memory systems, and external tools through a unified interface.

Instead of relying on a single model call, KoreAI organizes complex requests into smaller tasks, assigns them to specialized agents, manages context, and combines their results into a structured response.

The platform is designed for developers building AI-powered applications that require more than simple prompt-and-response interactions.

## The Problem

A single LLM call is easy. Building a reliable application around LLMs is considerably harder.

- **Complex tasks require coordination.** Requests involving research, analysis, code execution, and reporting often require several specialized steps.
- **Context is fragile.** Conversation history, user facts, and private documents must be stored, retrieved, and isolated appropriately.
- **Generated code is untrusted.** Agent-generated code must not be executed directly in the host environment.
- **Provider dependency creates risk.** Applications tied to a single model provider are exposed to outages, pricing changes, and model limitations.
- **Agent execution is difficult to observe.** Without structured logs, traces, and cost tracking, debugging and auditing become difficult.

## The Solution

KoreAI introduces an orchestration layer between applications and LLM providers.

Its architecture combines:

- **Multi-agent orchestration:** a planner decomposes requests into subtasks and dispatches them to specialized agents.
- **Specialized agents:** researcher, coder, analyst, and creative agents can work independently or concurrently.
- **Memory and RAG:** Redis manages short-term conversation state and user facts, while Qdrant provides vector-based document retrieval.
- **Sandboxed execution:** generated code runs in an isolated environment with execution time and resource constraints.
- **Tool registry:** Python functions, REST endpoints, and read-only SQL operations can be exposed to agents through structured tool definitions.
- **Provider abstraction:** a unified interface supports multiple LLM providers, model routing, and fallback configuration.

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

The following capabilities are planned and should not be considered implemented until merged and tested.

### Agent Capabilities

- Browser agent for dynamic data extraction.
- Reviewer agent for response validation.
- Guardian agent for policy and security checks.
- Graph RAG and relationship-aware retrieval.
- Episodic memory for long-term contextual recall.

### Multimodal Capabilities

- Voice input and output.
- Image and document understanding.
- Multimodal agent workflows.

### Platform Expansion

- Marketplace for custom agents and tools.
- Role-based access control (RBAC).
- Tenant-level tool and agent permissions.
- Third-party agent integrations.

### Reliability and Observability

- Expanded automated and end-to-end testing.
- Execution traces and agent-level observability.
- Token consumption and cost tracking.
- Improved failure recovery and execution controls.

## Project Structure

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

The internal structure may evolve as the project develops.

## Security Considerations

KoreAI handles model-generated outputs, external tools, documents, and potentially untrusted code. These capabilities require careful security controls.

Before using the platform with sensitive data or production workloads, validate:

- Tenant authorization and data isolation across all services.
- Sandbox isolation, network access restrictions, and resource limits.
- Tool permissions and execution boundaries.
- Secret management and API authentication.
- Input validation and protection against prompt injection.
- Logging policies that avoid exposing credentials or private documents.

Sandbox time limits alone are not a complete security boundary. The isolation environment and its configuration must be independently validated.

## Contributing

Contributions, bug reports, and feature proposals are welcome.

For larger changes, please open an issue before submitting a pull request so the proposed implementation can be discussed.

## License

KoreAI is released under the [MIT License](LICENSE).
