"""Metrics in the Prometheus text format, served at ``GET /metrics``.

What is measured (all names start with ``koreai_``):

- HTTP: requests by method, route template and status, and their duration.
- Runs: finished runs by status (``cancelled`` included), their duration
  and token usage, runs in flight; tasks by agent and status, their
  duration, and tasks retried after a transient failure.
- Models: LLM calls by provider, model and outcome (``ok``, ``error``),
  their latency, and prompt and completion tokens, and their cost (``LLM_PRICES``).
  Phase 6: calls skipped because a model's circuit breaker was open, the
  state of each breaker (0 closed, 1 half open, 2 open) and cache operations
  by cache (``llm``, ``embedding``) and result (``hit``, ``miss``, ``store``,
  ``error``).
- Tools: calls by tool and status, and their duration.
- Security: failed authentications by reason, Guardian blocks by target,
  and runs stopped by an execution limit.

Labels are bounded sets (route templates, agent, model and tool names from
configuration, fixed statuses); tenant ids, run ids and user names are never
labels. Each :class:`Metrics` has its own registry, so app instances (and
tests) do not share counters.
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from prometheus_client.exposition import CONTENT_TYPE_LATEST

CONTENT_TYPE = CONTENT_TYPE_LATEST

_FAST = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
_SLOW = (0.1, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 600)


class Metrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        r = self.registry
        self.http_requests = Counter(
            "koreai_http_requests",
            "HTTP requests handled.",
            ["method", "route", "status"],
            registry=r,
        )
        self.http_duration = Histogram(
            "koreai_http_request_duration_seconds",
            "Time to answer an HTTP request.",
            ["method", "route"],
            buckets=_FAST,
            registry=r,
        )
        self.runs = Counter("koreai_runs", "Finished runs.", ["status"], registry=r)
        self.runs_active = Gauge("koreai_runs_active", "Runs being executed.", registry=r)
        self.run_duration = Histogram(
            "koreai_run_duration_seconds",
            "Time from the start of a run to its end.",
            buckets=_SLOW,
            registry=r,
        )
        self.run_tokens = Counter("koreai_run_tokens", "Tokens used by runs.", ["type"], registry=r)
        self.tasks = Counter("koreai_tasks", "Finished tasks.", ["agent", "status"], registry=r)
        self.task_duration = Histogram(
            "koreai_task_duration_seconds",
            "Time an agent spent on a task.",
            ["agent"],
            buckets=_SLOW,
            registry=r,
        )
        self.llm_calls = Counter(
            "koreai_llm_calls", "LLM calls.", ["provider", "model", "outcome"], registry=r
        )
        self.llm_duration = Histogram(
            "koreai_llm_call_duration_seconds",
            "Latency of LLM calls.",
            ["provider", "model"],
            buckets=_SLOW,
            registry=r,
        )
        self.llm_tokens = Counter(
            "koreai_llm_tokens",
            "Tokens reported by model providers.",
            ["provider", "model", "type"],
            registry=r,
        )
        self.llm_costs = Counter(
            "koreai_llm_cost",
            "Cost of model calls with a price (LLM_PRICES), in LLM_PRICE_CURRENCY.",
            ["provider", "model"],
            registry=r,
        )
        self.llm_skips = Counter(
            "koreai_llm_skipped",
            "Model calls skipped because the model's circuit breaker was open.",
            ["provider", "model"],
            registry=r,
        )
        self.llm_circuits = Gauge(
            "koreai_llm_circuit_state",
            "Circuit breaker of each model: 0 closed, 1 half open, 2 open.",
            ["provider", "model"],
            registry=r,
        )
        self.cache_operations = Counter(
            "koreai_cache_operations",
            "Cache lookups and writes by cache and result.",
            ["cache", "result"],
            registry=r,
        )
        self.task_retries = Counter(
            "koreai_task_retries",
            "Agent tasks tried again after a transient failure.",
            ["agent"],
            registry=r,
        )
        self.tool_calls = Counter(
            "koreai_tool_calls", "Tool calls.", ["tool", "status"], registry=r
        )
        self.tool_duration = Histogram(
            "koreai_tool_call_duration_seconds",
            "Time to check and run a tool call.",
            ["tool"],
            buckets=_FAST,
            registry=r,
        )
        self.auth_failures = Counter(
            "koreai_auth_failures", "Rejected authentications.", ["reason"], registry=r
        )
        self.guardian_blocks = Counter(
            "koreai_guardian_blocks",
            "Guardian findings that blocked something.",
            ["target"],
            registry=r,
        )
        self.limits_hit = Counter(
            "koreai_execution_limits_hit",
            "Runs or requests stopped by an execution limit.",
            ["limit"],
            registry=r,
        )

    def render(self) -> bytes:
        return generate_latest(self.registry)

    # Hooks called by the components that are given a Metrics instance.

    def http_request(self, method: str, route: str, status: int, seconds: float) -> None:
        self.http_requests.labels(method, route, str(status)).inc()
        self.http_duration.labels(method, route).observe(seconds)

    def llm_call(
        self,
        provider: str,
        model: str,
        *,
        ok: bool,
        seconds: float,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        self.llm_calls.labels(provider, model, "ok" if ok else "error").inc()
        self.llm_duration.labels(provider, model).observe(seconds)
        if prompt_tokens:
            self.llm_tokens.labels(provider, model, "prompt").inc(prompt_tokens)
        if completion_tokens:
            self.llm_tokens.labels(provider, model, "completion").inc(completion_tokens)

    def llm_cost(self, provider: str, model: str, amount: float) -> None:
        self.llm_costs.labels(provider, model).inc(amount)

    def llm_skipped(self, provider: str, model: str) -> None:
        self.llm_skips.labels(provider, model).inc()

    def llm_circuit(self, provider: str, model: str, state: str) -> None:
        value = {"closed": 0, "half_open": 1, "open": 2}[state]
        self.llm_circuits.labels(provider, model).set(value)

    def cache_operation(self, cache: str, result: str, count: int = 1) -> None:
        self.cache_operations.labels(cache, result).inc(count)

    def task_retried(self, agent: str) -> None:
        self.task_retries.labels(agent).inc()

    def tool_call(self, tool: str, status: str, seconds: float) -> None:
        self.tool_calls.labels(tool, status).inc()
        self.tool_duration.labels(tool).observe(seconds)

    def task_finished(self, agent: str, status: str, seconds: float | None) -> None:
        self.tasks.labels(agent, status).inc()
        if seconds is not None:
            self.task_duration.labels(agent).observe(seconds)

    def run_finished(
        self, status: str, seconds: float | None, prompt_tokens: int, completion_tokens: int
    ) -> None:
        self.runs.labels(status).inc()
        if seconds is not None:
            self.run_duration.observe(seconds)
        if prompt_tokens:
            self.run_tokens.labels("prompt").inc(prompt_tokens)
        if completion_tokens:
            self.run_tokens.labels("completion").inc(completion_tokens)

    def auth_failure(self, reason: str) -> None:
        self.auth_failures.labels(reason).inc()

    def guardian_block(self, target: str) -> None:
        self.guardian_blocks.labels(target).inc()

    def limit_hit(self, limit: str) -> None:
        self.limits_hit.labels(limit).inc()
