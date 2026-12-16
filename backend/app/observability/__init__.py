"""Observability: request ids and logs, execution traces and metrics.

- Request context (Phase 1, extended in Phase 5): every HTTP request gets an
  id (``X-Request-ID``), its duration (``X-Process-Time-Ms``) and a log line;
  the id is on every log record and audit event of the request
  (:mod:`.context`, :mod:`.middleware`).
- Execution traces (Phase 5): every run records spans for planning, tasks,
  LLM calls (one per model attempt, so fallbacks and retries show), tool
  calls, document searches and the review (:mod:`.tracing`).
- Metrics (Phase 5): Prometheus metrics for HTTP, runs, tasks, LLM calls and
  tokens, tool calls, failed authentications, Guardian blocks and execution
  limits, at ``GET /metrics`` (:mod:`.metrics`).

Cost tracking (prices per model) is not implemented.
"""
