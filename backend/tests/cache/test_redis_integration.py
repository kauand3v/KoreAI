"""The Redis backend against a real Redis server.

Skipped unless ``REDIS_TEST_URL`` is set (CI runs a Redis service). Every key
is written under a random prefix, and the test database is never flushed.
"""

import asyncio
import os
import uuid

import pytest

from app.core.cache import Cache, RedisCache

pytestmark = pytest.mark.integration

URL = os.environ.get("REDIS_TEST_URL", "")


@pytest.fixture
def prefix():
    return f"koreai-test-{uuid.uuid4().hex[:8]}"


@pytest.mark.skipif(not URL, reason="REDIS_TEST_URL is not set")
def test_round_trip_and_expiry(prefix):
    async def scenario():
        backend = RedisCache(URL, timeout=1.0)
        try:
            await backend.ping()
            cache = Cache(backend, "it", 0.3, prefix=prefix)
            await cache.set_many({"a": {"v": 1}, "b": [0.5, 1.5]})
            assert await cache.get_many(["a", "b", "c"]) == [{"v": 1}, [0.5, 1.5], None]
            await cache.delete("b")
            assert await cache.get("b") is None
            await asyncio.sleep(0.5)
            assert await cache.get("a") is None
        finally:
            await backend.aclose()

    asyncio.run(scenario())


@pytest.mark.skipif(not URL, reason="REDIS_TEST_URL is not set")
def test_two_processes_share_entries(prefix):
    async def scenario():
        writer, reader = RedisCache(URL), RedisCache(URL)
        try:
            await Cache(writer, "it", 30, prefix=prefix).set("k", "shared")
            assert await Cache(reader, "it", 30, prefix=prefix).get("k") == "shared"
        finally:
            await writer.aclose()
            await reader.aclose()

    asyncio.run(scenario())


def test_an_unreachable_redis_is_a_miss():
    async def scenario():
        backend = RedisCache("redis://127.0.0.1:1/0", timeout=0.2)
        try:
            cache = Cache(backend, "it", 30)
            assert await cache.get("k") is None
            await cache.set("k", 1)  # does not raise
        finally:
            await backend.aclose()

    asyncio.run(scenario())
