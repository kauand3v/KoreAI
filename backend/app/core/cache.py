"""Distributed caching (Phase 6, "Introduce distributed caching").

Two layers:

- A **backend** stores bytes under keys with a time to live:
  :class:`RedisCache` (shared by every backend process and kept across
  restarts) or :class:`MemoryCache` (one process, for development and
  tests).
- A :class:`Cache` is one named use of a backend (``llm`` responses,
  ``embedding`` vectors) with its own TTL. It hashes its keys, stores JSON
  values and **never raises**: a backend that is down or slow (more than
  ``CACHE_TIMEOUT_SECONDS``) counts as a miss, is logged and counted
  (``koreai_cache_operations{result="error"}``), and the request goes on
  without the cache. The cache only saves work; it never decides an answer.

What is cached is decided by its users: the model router caches chat
answers (:mod:`app.core.llm.router`, off unless ``LLM_CACHE_TTL_SECONDS`` is
set) and the embedder caches vectors (:mod:`app.core.llm.embeddings`). Keys
always include the tenant, so one tenant never reads another tenant's
entries, and are SHA-256 hashes: no prompt or document text is stored in a
key. Values hold model answers and vectors; protect Redis like the database.

Settings (environment variables):

- ``CACHE_BACKEND``: ``none`` (default), ``memory`` or ``redis``.
- ``REDIS_URL`` (or ``REDIS_URL_FILE``, since it may hold a password):
  ``redis://``, ``rediss://`` (TLS) or ``unix://`` URL; required for ``redis``.
- ``CACHE_KEY_PREFIX``: prefix of every key (default ``koreai``), to share a
  Redis between deployments.
- ``CACHE_TIMEOUT_SECONDS``: most time one cache operation may take (0.5).
- ``CACHE_MEMORY_MAX_ENTRIES``: entries kept by the memory backend (10000).
- ``LLM_CACHE_TTL_SECONDS``: how long chat answers are reused; 0 (default)
  does not cache them.
- ``EMBEDDING_CACHE_TTL_SECONDS``: how long embedding vectors are reused
  (default 7 days); 0 does not cache them.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from abc import ABC, abstractmethod
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretStr, field_validator

from app.security.secrets import read_secret

logger = logging.getLogger(__name__)

CacheResult = Literal["hit", "miss", "store", "error"]


class CacheError(Exception):
    """The cache backend could not complete an operation."""


class CacheObserver(Protocol):
    """Counts cache operations (:class:`app.observability.metrics.Metrics`)."""

    def cache_operation(self, cache: str, result: CacheResult, count: int = 1) -> None: ...


class CacheBackend(ABC):
    """Stores bytes by key with a time to live. Methods raise :class:`CacheError`."""

    name: str

    @abstractmethod
    async def get_many(self, keys: Sequence[str]) -> list[bytes | None]:
        """The value of each key, or ``None`` when it is missing or expired."""

    @abstractmethod
    async def set_many(self, items: Mapping[str, bytes], ttl_seconds: float) -> None:
        """Store every item for ``ttl_seconds``."""

    @abstractmethod
    async def delete_many(self, keys: Sequence[str]) -> None:
        """Remove every key (missing keys are ignored)."""

    @abstractmethod
    async def ping(self) -> None:
        """Raise :class:`CacheError` unless the backend answers."""

    async def aclose(self) -> None:
        return None


class MemoryCache(CacheBackend):
    """A bounded in-process cache (least recently used entries are dropped)."""

    name = "memory"

    def __init__(self, max_entries: int = 10_000, *, clock: Callable[[], float] = time.monotonic):
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self.max_entries = max_entries
        self._clock = clock
        self._entries: OrderedDict[str, tuple[float, bytes]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

    async def get_many(self, keys: Sequence[str]) -> list[bytes | None]:
        now = self._clock()
        values: list[bytes | None] = []
        for key in keys:
            entry = self._entries.get(key)
            if entry is None or entry[0] <= now:
                self._entries.pop(key, None)
                values.append(None)
                continue
            self._entries.move_to_end(key)
            values.append(entry[1])
        return values

    async def set_many(self, items: Mapping[str, bytes], ttl_seconds: float) -> None:
        expires = self._clock() + ttl_seconds
        for key, value in items.items():
            self._entries[key] = (expires, value)
            self._entries.move_to_end(key)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)

    async def delete_many(self, keys: Sequence[str]) -> None:
        for key in keys:
            self._entries.pop(key, None)

    async def ping(self) -> None:
        return None


class RedisCache(CacheBackend):
    """Redis (or a Redis-compatible server such as Valkey), shared by every process."""

    name = "redis"

    def __init__(self, url: str, *, timeout: float = 0.5, client: Any | None = None):
        if client is None:
            import redis.asyncio as redis

            client = redis.Redis.from_url(
                url,
                socket_timeout=timeout,
                socket_connect_timeout=timeout,
                health_check_interval=30,
            )
        self._client = client
        self._timeout = timeout

    async def get_many(self, keys: Sequence[str]) -> list[bytes | None]:
        if not keys:
            return []
        values = await self._call(self._client.mget(list(keys)))
        return [v if isinstance(v, bytes) else None for v in values]

    async def set_many(self, items: Mapping[str, bytes], ttl_seconds: float) -> None:
        if not items:
            return
        milliseconds = max(1, int(ttl_seconds * 1000))

        async def write() -> None:
            async with self._client.pipeline(transaction=False) as pipe:
                for key, value in items.items():
                    pipe.set(key, value, px=milliseconds)
                await pipe.execute()

        await self._call(write())

    async def delete_many(self, keys: Sequence[str]) -> None:
        if keys:
            await self._call(self._client.delete(*keys))

    async def ping(self) -> None:
        await self._call(self._client.ping())

    async def aclose(self) -> None:
        try:
            await self._client.aclose()
        except Exception:  # noqa: BLE001 - closing must not fail the shutdown
            logger.warning("closing the Redis connection failed", exc_info=True)

    async def _call(self, awaitable: Any) -> Any:
        # The socket timeouts bound each network operation; this bounds the
        # whole call (connection, retries, pipeline) by the same limit, so a
        # slow Redis never holds a request longer than CACHE_TIMEOUT_SECONDS.
        try:
            return await asyncio.wait_for(awaitable, timeout=self._timeout)
        except TimeoutError as exc:
            raise CacheError("redis timed out") from exc
        except CacheError:
            raise
        except Exception as exc:  # redis.RedisError, OSError, ...
            raise CacheError(f"redis error: {type(exc).__name__}: {exc}") from exc


def cache_key(*parts: object) -> str:
    """A stable hash of ``parts`` (any JSON-serialisable values)."""
    encoded = json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class Cache:
    """One named use of a backend: JSON values, hashed keys, a TTL, no errors raised."""

    def __init__(
        self,
        backend: CacheBackend,
        name: str,
        ttl_seconds: float,
        *,
        prefix: str = "koreai",
        observer: CacheObserver | None = None,
    ):
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self.backend = backend
        self.name = name
        self.ttl_seconds = ttl_seconds
        self.prefix = prefix
        self.observer = observer

    def _full_key(self, key: str) -> str:
        return f"{self.prefix}:{self.name}:{key}"

    async def get(self, key: str) -> Any | None:
        return (await self.get_many([key]))[0]

    async def get_many(self, keys: Sequence[str]) -> list[Any | None]:
        if not keys:
            return []
        try:
            raw = await self.backend.get_many([self._full_key(k) for k in keys])
        except CacheError as exc:
            self._error("read", exc, len(keys))
            return [None] * len(keys)
        values: list[Any | None] = []
        for item in raw:
            value = None
            if item is not None:
                try:
                    value = json.loads(item)
                except ValueError:
                    logger.warning("unreadable cache entry ignored cache=%s", self.name)
            values.append(value)
        hits = sum(1 for v in values if v is not None)
        self._observe("hit", hits)
        self._observe("miss", len(values) - hits)
        return values

    async def set(self, key: str, value: Any) -> None:
        await self.set_many({key: value})

    async def set_many(self, items: Mapping[str, Any]) -> None:
        if not items:
            return
        encoded = {
            self._full_key(key): json.dumps(value, separators=(",", ":")).encode("utf-8")
            for key, value in items.items()
        }
        try:
            await self.backend.set_many(encoded, self.ttl_seconds)
        except CacheError as exc:
            self._error("write", exc, len(items))
            return
        self._observe("store", len(items))

    async def delete(self, key: str) -> None:
        """Remove ``key``, e.g. a value found unusable after it was stored."""
        try:
            await self.backend.delete_many([self._full_key(key)])
        except CacheError as exc:
            self._error("delete", exc, 1)

    def _error(self, operation: str, exc: CacheError, count: int) -> None:
        logger.warning(
            "cache %s failed cache=%s backend=%s error=%s",
            operation,
            self.name,
            self.backend.name,
            exc,
        )
        self._observe("error", count)

    def _observe(self, result: CacheResult, count: int) -> None:
        if self.observer is None or count <= 0:
            return
        try:
            self.observer.cache_operation(self.name, result, count)
        except Exception:
            logger.exception("cache metrics failed")


class CacheSettings(BaseModel):
    backend: Literal["none", "memory", "redis"] = "none"
    redis_url: SecretStr | None = None
    key_prefix: str = Field(default="koreai", pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    timeout_seconds: float = Field(default=0.5, gt=0, le=10)
    memory_max_entries: int = Field(default=10_000, ge=1)
    llm_ttl_seconds: float = Field(default=0.0, ge=0)
    embedding_ttl_seconds: float = Field(default=7 * 24 * 3600.0, ge=0)

    @field_validator("redis_url")
    @classmethod
    def _check_url(cls, url: SecretStr | None) -> SecretStr | None:
        if url is not None:
            scheme = urlsplit(url.get_secret_value()).scheme
            if scheme not in ("redis", "rediss", "unix"):
                raise ValueError("REDIS_URL must be a redis://, rediss:// or unix:// URL")
        return url

    @property
    def enabled(self) -> bool:
        return self.backend != "none"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> CacheSettings:
        env = os.environ if env is None else env
        keys = {
            "backend": "CACHE_BACKEND",
            "key_prefix": "CACHE_KEY_PREFIX",
            "timeout_seconds": "CACHE_TIMEOUT_SECONDS",
            "memory_max_entries": "CACHE_MEMORY_MAX_ENTRIES",
            "llm_ttl_seconds": "LLM_CACHE_TTL_SECONDS",
            "embedding_ttl_seconds": "EMBEDDING_CACHE_TTL_SECONDS",
        }
        values: dict[str, object] = {
            field: value for field, key in keys.items() if (value := env.get(key, "").strip())
        }
        if isinstance(values.get("backend"), str):
            values["backend"] = str(values["backend"]).lower()
        if url := read_secret("REDIS_URL", env):
            values["redis_url"] = SecretStr(url)
        settings = cls.model_validate(values)
        if settings.backend == "redis" and settings.redis_url is None:
            raise ValueError("CACHE_BACKEND=redis requires REDIS_URL")
        return settings


def build_cache_backend(settings: CacheSettings) -> CacheBackend | None:
    """The configured backend, or ``None`` with ``CACHE_BACKEND=none``."""
    if settings.backend == "memory":
        return MemoryCache(settings.memory_max_entries)
    if settings.backend == "redis":
        if settings.redis_url is None:
            raise ValueError("CACHE_BACKEND=redis requires REDIS_URL")
        return RedisCache(settings.redis_url.get_secret_value(), timeout=settings.timeout_seconds)
    return None
