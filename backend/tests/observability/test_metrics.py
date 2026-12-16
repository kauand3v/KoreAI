"""Metrics: what components report and how /metrics is served."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.core.llm import (
    ChatRequest,
    ChatResponse,
    Message,
    ModelRouter,
    ProviderRegistry,
    ProviderUnavailableError,
    Usage,
)
from app.core.llm.base import LLMProvider
from app.main import create_app
from app.observability.metrics import Metrics
from app.observability.tracing import Trace, use_trace

TOKEN = "m" * 40


def sample(metrics: Metrics, name: str, **labels) -> float | None:
    return metrics.registry.get_sample_value(name, labels)


class Provider(LLMProvider):
    def __init__(self, name, fail=False):
        self.name = name
        self.fail = fail

    async def chat(self, request, model):
        if self.fail:
            raise ProviderUnavailableError(self.name, "down")
        return ChatResponse(
            content="hi",
            provider=self.name,
            model=model,
            usage=Usage(prompt_tokens=7, completion_tokens=3),
        )


def test_the_router_reports_every_attempt_and_traces_fallbacks():
    metrics = Metrics()
    router = ModelRouter(
        ProviderRegistry([Provider("down", fail=True), Provider("up")]),
        "down/m1",
        ["up/m2"],
        metrics=metrics,
    )
    trace = Trace("t1")
    request = ChatRequest(messages=[Message(role="user", content="hello")])
    with use_trace(trace):
        asyncio.run(router.chat(request))

    assert sample(metrics, "koreai_llm_calls_total", provider="down", model="m1", outcome="error")
    assert sample(metrics, "koreai_llm_calls_total", provider="up", model="m2", outcome="ok") == 1
    tokens = sample(metrics, "koreai_llm_tokens_total", provider="up", model="m2", type="prompt")
    assert tokens == 7
    first, second = trace.spans
    assert (first.name, first.status, first.attributes["fallback"]) == ("llm.chat", "error", False)
    assert first.attributes["retryable"] is True
    assert (second.status, second.attributes["fallback"], second.attributes["attempt"]) == (
        "ok",
        True,
        2,
    )
    assert second.attributes["prompt_tokens"] == 7
    assert "hello" not in str(trace.spans)  # prompts are never recorded


def test_metrics_are_off_by_default(client):
    assert client.get("/metrics").status_code == 404


def test_enabling_metrics_requires_a_strong_token():
    with pytest.raises(ValidationError, match="METRICS_TOKEN"):
        Settings(_env_file=None, metrics_enabled=True, metrics_token="short")  # noqa: S106 - fake


@pytest.fixture
def metrics_client():
    settings = Settings(
        _env_file=None, environment="test", metrics_enabled=True, metrics_token=TOKEN
    )
    with TestClient(create_app(settings)) as client:
        yield client


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"X-API-Key": TOKEN}])
def test_metrics_need_the_token(metrics_client, headers):
    assert metrics_client.get("/metrics", headers=headers).status_code == 401


def test_http_requests_are_counted_by_route_template(metrics_client):
    metrics_client.get("/health")
    metrics_client.get("/does-not-exist")
    response = metrics_client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    assert 'koreai_http_requests_total{method="GET",route="/health",status="200"} 1.0' in body
    assert 'route="unmatched",status="404"' in body
    assert "koreai_runs_active" in body
