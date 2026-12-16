"""Cache backends, the cache layer and its settings (no Redis server needed)."""

import asyncio

import pytest

from app.core.cache import (
    Cache,
    CacheBackend,
    CacheError,
    CacheSettings,
    MemoryCache,
    RedisCache,
    build_cache_backend,
    cache_key,
)
from app.observability.metrics import Metrics


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def run(coro):
    return asyncio.run(coro)


# Memory backend


def test_memory_cache_expires_entries():
    clock = Clock()
    cache = MemoryCache(clock=clock)
    run(cache.set_many({"a": b"1", "b": b"2"}, 10))
    assert run(cache.get_many(["a", "b", "c"])) == [b"1", b"2", None]
    clock.now = 10
    assert run(cache.get_many(["a"])) == [None]
    assert len(cache) == 1  # "a" was dropped when read expired


def test_memory_cache_drops_least_recently_used_entries():
    cache = MemoryCache(2, clock=Clock())
    run(cache.set_many({"a": b"1", "b": b"2"}, 60))
    run(cache.get_many(["a"]))  # "a" is now the most recently used
    run(cache.set_many({"c": b"3"}, 60))
    assert run(cache.get_many(["a", "b", "c"])) == [b"1", None, b"3"]


def test_memory_cache_needs_room():
    with pytest.raises(ValueError):
        MemoryCache(0)


# Redis backend, with a fake client


class FakePipeline:
    def __init__(self, client):
        self.client = client
        self.ops = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def set(self, key, value, px):
        self.ops.append((key, value, px))

    async def execute(self):
        if self.client.error:
            raise self.client.error
        for key, value, px in self.ops:
            self.client.data[key] = (value, px)


class FakeRedis:
    def __init__(self, error=None, delay=0.0):
        self.data = {}
        self.error = error
        self.delay = delay
        self.closed = False

    async def mget(self, keys):
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return [self.data.get(k, (None,))[0] for k in keys]

    def pipeline(self, transaction):
        assert transaction is False
        return FakePipeline(self)

    async def delete(self, *keys):
        if self.error:
            raise self.error
        for key in keys:
            self.data.pop(key, None)

    async def ping(self):
        if self.error:
            raise self.error
        return True

    async def aclose(self):
        self.closed = True


def test_redis_cache_reads_and_writes_with_ttl_in_milliseconds():
    client = FakeRedis()
    cache = RedisCache("redis://unused", client=client)
    run(cache.set_many({"k1": b"v1", "k2": b"v2"}, 1.5))
    assert client.data == {"k1": (b"v1", 1500), "k2": (b"v2", 1500)}
    assert run(cache.get_many(["k1", "nope"])) == [b"v1", None]
    assert run(cache.get_many([])) == []
    run(cache.delete_many(["k1", "nope"]))
    run(cache.delete_many([]))
    assert client.data == {"k2": (b"v2", 1500)}
    run(cache.ping())
    run(cache.aclose())
    assert client.closed


def test_redis_errors_become_cache_errors():
    cache = RedisCache("redis://unused", client=FakeRedis(error=ConnectionError("refused")))
    with pytest.raises(CacheError, match="ConnectionError"):
        run(cache.get_many(["k"]))
    with pytest.raises(CacheError):
        run(cache.set_many({"k": b"v"}, 1))
    with pytest.raises(CacheError):
        run(cache.delete_many(["k"]))
    with pytest.raises(CacheError):
        run(cache.ping())


def test_a_slow_redis_times_out():
    cache = RedisCache("redis://unused", timeout=0.01, client=FakeRedis(delay=1))
    with pytest.raises(CacheError, match="timed out"):
        run(cache.get_many(["k"]))


def test_redis_is_given_no_more_than_the_cache_timeout():
    # 1.5x the timeout: a miss, as documented ("slower than
    # CACHE_TIMEOUT_SECONDS counts as a miss"), not a longer wait.
    cache = RedisCache("redis://unused", timeout=0.2, client=FakeRedis(delay=0.3))
    with pytest.raises(CacheError, match="timed out"):
        run(cache.get_many(["k"]))


def test_redis_cache_builds_a_real_client_from_the_url():
    cache = RedisCache("redis://localhost:6390/2", timeout=0.2)
    kwargs = cache._client.connection_pool.connection_kwargs
    assert kwargs["port"] == 6390
    assert kwargs["db"] == 2
    assert kwargs["socket_timeout"] == 0.2
    run(cache.aclose())


# Cache layer


class Broken(CacheBackend):
    name = "broken"

    async def get_many(self, keys):
        raise CacheError("down")

    async def set_many(self, items, ttl_seconds):
        raise CacheError("down")

    async def delete_many(self, keys):
        raise CacheError("down")

    async def ping(self):
        raise CacheError("down")


def test_cache_layer_stores_json_under_prefixed_hashed_keys():
    backend = MemoryCache(clock=Clock())
    metrics = Metrics()
    cache = Cache(backend, "llm", 60, prefix="tenant-a-env", observer=metrics)
    key = cache_key("chat", "tenant", {"messages": ["hi"]})
    assert len(key) == 64 and "hi" not in key

    assert run(cache.get(key)) is None
    run(cache.set(key, {"content": "hello"}))
    assert run(cache.get(key)) == {"content": "hello"}
    assert list(backend._entries) == [f"tenant-a-env:llm:{key}"]
    run(cache.delete(key))
    run(cache.delete(key))  # already gone: nothing to do
    assert list(backend._entries) == []

    ops = metrics.cache_operations
    assert ops.labels("llm", "miss")._value.get() == 1
    assert ops.labels("llm", "store")._value.get() == 1
    assert ops.labels("llm", "hit")._value.get() == 1


def test_cache_key_is_stable_and_order_independent_for_mappings():
    assert cache_key({"a": 1, "b": 2}) == cache_key({"b": 2, "a": 1})
    assert cache_key("x", 1) != cache_key("x", 2)


def test_a_failing_backend_is_a_miss_and_never_raises(caplog):
    metrics = Metrics()
    cache = Cache(Broken(), "embedding", 60, observer=metrics)
    assert run(cache.get_many(["a", "b"])) == [None, None]
    run(cache.set_many({"a": [1.0]}))  # no exception
    run(cache.delete("a"))  # no exception
    assert metrics.cache_operations.labels("embedding", "error")._value.get() == 4
    assert "cache read failed" in caplog.text


def test_unreadable_entries_are_misses():
    backend = MemoryCache(clock=Clock())
    run(backend.set_many({"koreai:llm:k": b"{not json"}, 60))
    assert run(Cache(backend, "llm", 60).get("k")) is None


def test_cache_layer_needs_a_positive_ttl():
    with pytest.raises(ValueError):
        Cache(MemoryCache(), "llm", 0)


def test_observer_failures_are_contained():
    class BadObserver:
        def cache_operation(self, *args, **kwargs):
            raise RuntimeError("boom")

    cache = Cache(MemoryCache(clock=Clock()), "llm", 60, observer=BadObserver())
    run(cache.set("k", 1))
    assert run(cache.get("k")) == 1


# Settings


def test_settings_default_to_no_cache():
    settings = CacheSettings.from_env({})
    assert not settings.enabled
    assert build_cache_backend(settings) is None
    assert settings.llm_ttl_seconds == 0
    assert settings.embedding_ttl_seconds == 7 * 24 * 3600


def test_settings_for_redis(tmp_path):
    url_file = tmp_path / "redis-url"
    url_file.write_text("rediss://:secret@redis.example:6380/1\n")
    settings = CacheSettings.from_env(
        {
            "CACHE_BACKEND": "Redis",
            "REDIS_URL_FILE": str(url_file),
            "CACHE_KEY_PREFIX": "koreai-prod",
            "CACHE_TIMEOUT_SECONDS": "0.25",
            "LLM_CACHE_TTL_SECONDS": "600",
            "EMBEDDING_CACHE_TTL_SECONDS": "0",
        }
    )
    assert settings.backend == "redis"
    assert settings.redis_url.get_secret_value().startswith("rediss://")
    assert "secret" not in repr(settings)
    assert settings.key_prefix == "koreai-prod"
    assert settings.llm_ttl_seconds == 600
    backend = build_cache_backend(settings)
    assert isinstance(backend, RedisCache)
    run(backend.aclose())


def test_memory_backend_from_settings():
    backend = build_cache_backend(
        CacheSettings.from_env({"CACHE_BACKEND": "memory", "CACHE_MEMORY_MAX_ENTRIES": "5"})
    )
    assert isinstance(backend, MemoryCache) and backend.max_entries == 5


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"CACHE_BACKEND": "redis"}, "requires REDIS_URL"),
        ({"CACHE_BACKEND": "redis", "REDIS_URL": "http://x"}, "redis://"),
        ({"CACHE_BACKEND": "memcached"}, "backend"),
        ({"CACHE_KEY_PREFIX": "has space"}, "key_prefix"),
        ({"LLM_CACHE_TTL_SECONDS": "-1"}, "llm_ttl_seconds"),
    ],
)
def test_invalid_settings_are_refused(env, message):
    with pytest.raises(ValueError, match=message):
        CacheSettings.from_env(env)
