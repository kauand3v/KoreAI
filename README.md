# KoreAI

**A multi-agent orchestration platform for LLMs: planning, memory, tools, and sandboxed code execution behind a single API.**

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![Node.js](https://img.shields.io/badge/Node.js-20+-339933?logo=nodedotjs&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

---

## The Problem

A single LLM call is easy. A production system built on LLMs is not:

- **Multi-step tasks break single prompts.** "Query sales data, chart it, and write a summary" needs planning, tool use, and several specialized steps.
- **Context is fragile.** Conversation state, user facts, and private documents have to be stored, retrieved, and isolated per tenant.
- **Agent-generated code is untrusted.** Running it without isolation is a security incident waiting to happen.
- **Provider lock-in and outages.** Hard-coding one model provider means no failover and no cost control.
- **Black-box behavior.** Without logs, traces, and cost tracking, you cannot debug or audit agent decisions.

## The Solution

KoreAI puts an orchestration layer between your users and your LLM providers:

- **Multi-agent orchestration**: a planner decomposes a request into subtasks and dispatches them to role-specific agents (researcher, coder, analyst, creative) that can run concurrently.
- **RAG and memory**: Redis holds short-term conversation state and user facts; Qdrant holds document embeddings for retrieval-augmented answers, with payload filtering for tenant isolation.
- **Sandboxed code execution**: agent-generated code runs in an isolated environment with time and resource limits.
- **Tool registry**: Python functions, REST endpoints, and read-only SQL exposed to agents through JSON-schema tool definitions.
- **Provider abstraction**: one LLM interface over multiple providers, with model routing and fallback.

## Architecture

```mermaid
flowchart TB
    subgraph Clients["Clients"]
        Web["Web UI (Next.js)"]
        REST["REST / WebSocket clients"]
        CLI["CLI (Python)"]
    end

    subgraph Gateway["API Gateway (Node.js + TypeScript)"]
        Auth["JWT auth"]
        Rate["Rate limiting"]
        San["Input sanitization"]
    end

    subgraph Core["Orchestration Engine (Python 3.11+)"]
        Planner["Task planner"]
        Dispatcher["Dispatcher"]
        subgraph Agents["Agent pool"]
            Researcher["Researcher"]
            Coder["Coder"]
            Analyst["Analyst"]
            Creative["Creative"]
        end
    end

    subgraph Services["Shared services"]
        Redis[("Redis: memory + pub/sub")]
        Qdrant[("Qdrant: vector store")]
        Tools["Tool registry"]
        LLM["LLM pool: OpenAI, Anthropic, Google"]
        Sandbox["Sandbox: gVisor"]
    end

    Postgres[("PostgreSQL: users, logs, billing")]

    Web --> Auth
    REST --> Auth
    CLI --> Auth
    Auth --> Rate --> San
    San -->|"Redis pub/sub"| Planner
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
    Creative --> LLM
    Planner --> LLM
    Gateway --> Postgres
```

**Request flow:** the gateway authenticates and sanitizes the request, then publishes it to the orchestrator over Redis. The planner builds a task plan, the dispatcher runs agents (in parallel where possible), and the synthesized result is returned as JSON or streamed back.

## Current Features

> Keep this list limited to what is merged on `main`. Move anything unfinished to the Roadmap.

- Role-based agents (researcher, coder, analyst, creative) built on an abstract `BaseAgent`
- Custom agents via subclassing, with per-agent system prompt and tool list
- Concurrent agent execution with `asyncio`
- Short-term memory (conversation buffer with TTL) and user facts in Redis
- Document retrieval over Qdrant embeddings with per-tenant payload filtering
- Tool registry with a `@tool` decorator and JSON-schema definitions
- Sandboxed code execution with time limits
- Multi-provider LLM layer with a default and a fallback model
- JWT authentication and rate limiting at the gateway
- REST API and WebSocket interface

## Tech Stack

| Layer | Technology | Why |
|---|---|---|
| Orchestrator and agents | Python 3.11+, asyncio, LangChain, Pydantic | The AI ecosystem lives in Python; asyncio gives cheap concurrency for agents |
| API Gateway | Node.js 20+, TypeScript, Express/Fastify | Non-blocking I/O for many concurrent HTTP and WebSocket connections |
| Web UI | Next.js, React, TailwindCSS | SSR and a shared TypeScript ecosystem with the gateway |
| Memory and messaging | Redis | Low-latency state, TTLs, pub/sub between gateway and core |
| Vector store | Qdrant | Fast similarity search with payload filtering for multi-tenancy |
| Relational store | PostgreSQL | Users, audit logs, billing, JSONB agent configs |
| Infrastructure | Docker, Docker Compose | Reproducible local environment |

## Quick Start

**Prerequisites:** Docker and Docker Compose, Python 3.11+, Node.js 20+, and at least one LLM provider API key.

**1. Clone and configure**

```bash
git clone https://github.com/kauandias747474-hue/KoreAI.git
cd KoreAI
cp .env.example .env    # add your API keys
```

**2. Start the infrastructure (PostgreSQL, Redis, Qdrant)**

```bash
docker-compose -f infrastructure/docker-compose.dev.yml up -d
```

Check that everything is healthy:

```bash
docker-compose -f infrastructure/docker-compose.dev.yml ps
```

**3. Start the Python core**

```bash
cd core
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

**4. Start the API gateway**

```bash
cd api
npm install
npm run dev
```

**5. (Optional) Start the web UI**

```bash
cd web
npm install
npm run dev
```

Open `http://localhost:3000`.

**Alternative: run the API and core in containers too**

```bash
docker-compose -f infrastructure/docker-compose.dev.yml --profile app up -d --build
```

**Send a request**

```bash
curl -X POST http://localhost:3001/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_JWT" \
  -d '{"message": "Summarize the key points of our Q2 report.", "stream": false}'
```

**Stop everything**

```bash
docker-compose -f infrastructure/docker-compose.dev.yml down      # keep data
docker-compose -f infrastructure/docker-compose.dev.yml down -v   # wipe volumes
```

### Key environment variables

| Variable | Purpose | Default |
|---|---|---|
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY` | LLM providers | none |
| `DEFAULT_MODEL` / `FALLBACK_MODEL` | Model routing | none |
| `DATABASE_URL` | PostgreSQL connection | `postgresql://koreai:koreai@localhost:5432/koreai` |
| `REDIS_URL` | Redis connection | `redis://localhost:6379` |
| `QDRANT_URL` | Qdrant connection | `http://localhost:6333` |
| `MAX_PARALLEL_AGENTS` | Concurrent agent limit | `5` |
| `SANDBOX_ENABLED` | Enable sandboxed code execution | `true` |

## Roadmap

- **Browser agent**: headless browser for dynamic data extraction
- **Graph RAG and episodic memory**: relationship-aware retrieval and recall of past conversations
- **Voice and vision**: speech input/output and image/document understanding
- **Reviewer and guardian agents**: fact-checking and policy checks before responses are returned
- **Marketplace and RBAC**: tenant-level tool and agent permissions, third-party agent submissions

## Project Structure

```
KoreAI/
├── api/              # Node.js + TypeScript gateway
├── core/             # Python orchestrator, agents, memory, tools
├── web/              # Next.js frontend
├── infrastructure/   # Docker Compose, Kubernetes, Terraform
└── docs/
```

## Contributing

Issues and pull requests are welcome. Please open an issue to discuss larger changes first.

## License

[MIT](LICENSE)
