# Go gateway evaluation (Phase 6)

The spec lists an "optional Go gateway" among planned additions, and Phase 6
asks to evaluate it. This document records what the prototype does, what it
costs, what is wrong with it, and the decision.

## Decision

**Not adopted for now.** Model routing, fallback, circuit breaking and caching
stay inside the backend (Phase 6), where they see the whole request, the
authenticated tenant and the agent that is asking. The prototype stays in
`prototypes/` for reference and is not built or deployed.

The ideas worth keeping were carried into the backend, with the defects below
fixed: a circuit breaker per model, a Redis cache that never blocks a request,
and metrics that never slow the request path. The conditions to revisit the
decision are listed at the end.

## What was evaluated

`prototypes/kore-ai/` (Go module `kore-ai`, Go 1.24, one dependency:
`github.com/redis/go-redis/v9`):

| File | Role |
| --- | --- |
| `kore-ai/kore-ai/proxy/main.go` | HTTP server on `:8080` with `POST /v1/chat/completions` (OpenAI format) and `GET /health` |
| `kore-ai/kore-ai/proxy/proxyconnector.go` | Translates the request to Ollama's `/api/chat` and the answer back |
| `kore-ai/kore-ai/proxy/circuitbreaker.go` | Sends traffic to a fallback model when the primary fails |
| `kore-ai/kore-ai/proxy/cache.go` | Redis cache of answers, keyed by tenant and prompt |
| `kore-ai/kore-ai/proxy/metrics.go` | Buffered channel of per-request metrics, written to the log |
| `core/types/gateway-types.go` | Request, response and configuration types |
| `kore-ai/security/*.go` | Guardian middleware, isolation engine and audit logger; not used by the proxy |

`go build ./...` and `go vet ./...` pass. There are no Go tests.

## Measurements

Setup: 4 vCPU container (Intel Xeon 2.30 GHz), Go 1.24.7, Redis 7.0 on
localhost, and a fake Ollama written in Go that answers at once, so the numbers
show only what the gateway adds, not model time. A small Go client sent
3,000 requests one at a time, then 5,000 with 16 in parallel.

| Path | Sequential p50 / p99 | 16 in parallel p50 / p99 | Throughput (16 in parallel) |
| --- | --- | --- | --- |
| Client to fake Ollama directly | 0.12 / 0.24 ms | 0.17 / 1.50 ms | 61,760 req/s |
| Through the gateway, cache miss | 0.47 / 0.87 ms | 0.95 / 4.15 ms | 14,196 req/s |
| Through the gateway, cache hit | 0.37 / 0.71 ms | 0.40 / 1.83 ms | 33,080 req/s |

For comparison, the backend's own routing (`ModelRouter.chat` with circuit
breakers, against an instant in-process provider, 5,000 calls) adds 0.007 ms at
p50 without a cache and 0.022 ms with the in-memory cache.

What this means: the gateway is fast, but it is an extra network hop. The
backend still has to call a model for every agent step, so putting the gateway
in front of the providers adds about 0.35 ms per call and removes nothing.
Next to a real model call, which the fake Ollama replaces, the difference
between Go and Python here does not matter.

## Findings

Each finding was reproduced against the running prototype, except where the
"Seen" column says it comes from reading the code.

| # | Finding | Where | Seen |
| --- | --- | --- | --- |
| 1 | **No authentication.** Anyone who reaches port 8080 can use the models. | `main.go` | Requests without credentials answered 200 |
| 2 | **The caller picks the tenant.** It comes from the `X-Tenant-ID` header or a `tenant_id` field in the body, else `default`, so any caller can read or poison any tenant's cache. | `tenantFromRequest` in `main.go` | Wrote as tenant `acme` by header, read it back by body field |
| 3 | **Wrong answers from the cache.** The key is only the tenant and the last user message, lowercased with spaces collapsed. The system prompt, earlier messages, the model and the parameters are ignored. | `cacheKey` in `cache.go`, `lastUserPrompt` in `main.go` | "Summarize contract 17" under a French system prompt was returned for "summarize CONTRACT 17" under a SQL tool prompt |
| 4 | **The breaker almost never opens.** Successes and failures add up forever while it is closed, so after N successes it takes about N failures before it opens. There is no per-request fallback either: until it opens, every request fails. | `RecordResult` in `circuitbreaker.go`, `handleChatCompletions` | After 5,000 successes, Ollama was stopped: 12 of 12 requests failed with 502 and `/health` still said `CLOSED` |
| 5 | **Half-open lets everything through.** The comment promises one test request, but every request goes to the primary while half-open. Results of fallback calls are also counted as the primary's. | `SelectModel` and `RecordResult` in `circuitbreaker.go` | Code |
| 6 | **The requested model and parameters are dropped.** `model` is ignored (the breaker chooses), `temperature` and `max_tokens` are not sent, and `stream: true` gets a plain JSON answer. | `ForwardToOllama` in `proxyconnector.go` | Asked for `gpt-4o` with `stream: true`, got JSON from `hermes3:70b` |
| 7 | **Ollama only, no tools.** Messages are plain text, so tool calls, which the backend's agents use (Phase 4), cannot pass through. | `proxyconnector.go`, `gateway-types.go` | Code |
| 8 | **Internal errors reach the client.** A failed call returns the upstream error text, including the internal Ollama address. | `handleChatCompletions` | 502 body named `http://localhost:11434/api/chat` |
| 9 | **Hard-coded endpoints.** Ollama is a constant (`gwConfig.OllamaURL` is never used) and Redis is `localhost:6379` without a password. | `proxyconnector.go`, `main.go` | Code |
| 10 | **Metrics are only log lines,** dropped when the buffer is full; nothing a monitoring system can scrape. | `metrics.go` | Code |
| 11 | **Every answer looks finished.** `finish_reason` is always `stop`, so answers cut by a token limit are cached and returned as complete. | `mapToOpenAIResponse` in `proxyconnector.go` | Code |

## Compared with the backend after Phase 6

| Concern | Go prototype | Backend (Phase 6) |
| --- | --- | --- |
| Authentication and tenant | None; tenant from the caller | Per-tenant API keys bind the tenant (the shared key, which takes it from `X-Tenant-ID`, is refused in production) |
| Providers | Ollama | Ollama, OpenAI, Anthropic, Google |
| Fallback | Only after the breaker opens (finding 4) | Every request tries the next model in its chain at once |
| Circuit breaker | One per gateway, cumulative counts | One per model, opens after N consecutive failures, single half-open probe |
| Routes | One primary and one fallback | Per-agent chains (`MODEL_ROUTES`) |
| Cache key | Tenant and last user message | Tenant and the whole request (messages, tools, model chain, parameters) |
| What is cached | Every answer | Complete text answers only (no tool calls, no truncated answers), and embeddings |
| Cache failure | Logged, counted as a miss | Logged, counted as a miss, and counted in `/metrics` |
| Metrics | Log lines | Prometheus counters and gauges, including breaker state and cache results |
| Tests | None | Unit tests and a Redis integration test |

## Revisit when

Adopt a gateway only when one of these becomes true, and measure again then:

- The planned API gateway work (request rate limiting, the WebSocket interface)
  is scheduled and needs a separate edge process.
- Several backend replicas run behind one entry point. That needs PostgreSQL
  persistence first (see [deployment.md](deployment.md#scaling)).
- Profiling shows the backend's HTTP layer, not the models, limiting
  throughput.

Whatever gateway is built then must: authenticate with the backend's API keys
and never take the tenant from request content; key any cache on the whole
request; pass the model, parameters, tools and streaming through unchanged;
expose Prometheus metrics; read every endpoint and credential from
configuration; and come with tests.
