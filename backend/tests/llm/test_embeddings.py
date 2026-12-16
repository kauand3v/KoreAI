"""Embedding adapters and the Embedder. HTTP is mocked: no network calls."""

import asyncio

import httpx
import pytest

from app.core.llm import (
    ConfigurationError,
    Embedder,
    OllamaProvider,
    OpenAIProvider,
    ProviderRegistry,
    ProviderResponseError,
    ProviderUnavailableError,
    build_embedder,
)

from .conftest import FakeProvider, json_body, mock_client


def test_ollama_embed_posts_the_batch_and_reads_vectors():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json_body(request)))
        return httpx.Response(
            200,
            json={
                "model": "nomic-embed-text",
                "embeddings": [[0.1, 0.2], [0.3, 0.4]],
                "prompt_eval_count": 7,
            },
        )

    provider = OllamaProvider("http://ollama:11434", client=mock_client(handler))
    response = asyncio.run(provider.embed(["a", "b"], "nomic-embed-text"))

    assert seen == [("/api/embed", {"model": "nomic-embed-text", "input": ["a", "b"]})]
    assert response.vectors == [[0.1, 0.2], [0.3, 0.4]]
    assert response.usage.prompt_tokens == 7


def test_openai_embed_orders_vectors_by_index():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        assert request.headers["authorization"] == "Bearer sk-test"
        assert json_body(request) == {"model": "text-embedding-3-small", "input": ["a", "b"]}
        return httpx.Response(
            200,
            json={
                "data": [{"index": 1, "embedding": [2.0]}, {"index": 0, "embedding": [1.0]}],
                "model": "text-embedding-3-small",
                "usage": {"prompt_tokens": 4, "total_tokens": 4},
            },
        )

    provider = OpenAIProvider("sk-test", client=mock_client(handler))
    response = asyncio.run(provider.embed(["a", "b"], "text-embedding-3-small"))

    assert response.vectors == [[1.0], [2.0]]
    assert response.usage.prompt_tokens == 4


@pytest.mark.parametrize(
    "body",
    [
        {"embeddings": [[0.1]]},  # one vector for two inputs
        {"embeddings": [[0.1], "x"]},
        {"embeddings": [[0.1], []]},
        {"embeddings": [[0.1], [True]]},
        {},
    ],
)
def test_ollama_malformed_embeddings_are_provider_errors(body):
    provider = OllamaProvider(client=mock_client(lambda r: httpx.Response(200, json=body)))
    with pytest.raises(ProviderResponseError):
        asyncio.run(provider.embed(["a", "b"], "m"))


@pytest.mark.parametrize("body", [{"data": "x"}, {"data": [{"embedding": [1.0]}]}])
def test_openai_malformed_embeddings_are_provider_errors(body):
    provider = OpenAIProvider("k", client=mock_client(lambda r: httpx.Response(200, json=body)))
    with pytest.raises(ProviderResponseError):
        asyncio.run(provider.embed(["a"], "m"))


def test_embed_errors_are_mapped_like_chat_errors():
    provider = OllamaProvider(client=mock_client(lambda r: httpx.Response(503, text="down")))
    with pytest.raises(ProviderUnavailableError):
        asyncio.run(provider.embed(["a"], "m"))


def test_embedder_batches_and_sums_usage():
    batches = []

    def handler(request: httpx.Request) -> httpx.Response:
        texts = json_body(request)["input"]
        batches.append(texts)
        return httpx.Response(
            200,
            json={"embeddings": [[float(len(t)), 1.0] for t in texts], "prompt_eval_count": 1},
        )

    embedder = Embedder(OllamaProvider(client=mock_client(handler)), "m", batch_size=2)
    result = asyncio.run(embedder.embed(["a", "bb", "ccc"]))

    assert batches == [["a", "bb"], ["ccc"]]
    assert result.vectors == [[1.0, 1.0], [2.0, 1.0], [3.0, 1.0]]
    assert result.dimension == 2 and result.usage.prompt_tokens == 2
    assert embedder.model_ref == "ollama/m"


def test_embedder_rejects_vectors_of_different_sizes():
    sizes = iter([[[1.0, 2.0]], [[1.0]]])
    provider = OllamaProvider(
        client=mock_client(lambda r: httpx.Response(200, json={"embeddings": next(sizes)}))
    )
    with pytest.raises(ProviderResponseError, match="different sizes"):
        asyncio.run(Embedder(provider, "m", batch_size=1).embed(["a", "b"]))


def test_build_embedder_needs_a_provider_that_embeds():
    registry = ProviderRegistry([OllamaProvider(), FakeProvider("chat-only")])

    assert build_embedder(registry, "ollama/nomic-embed-text").model_ref == (
        "ollama/nomic-embed-text"
    )
    with pytest.raises(ConfigurationError, match="does not support embeddings"):
        build_embedder(registry, "chat-only/x")
    with pytest.raises(ConfigurationError, match="not configured"):
        build_embedder(registry, "openai/text-embedding-3-small")
