"""Qdrant vector store, over Qdrant's REST API.

All tenants share one collection (``QDRANT_COLLECTION``), partitioned by the
``tenant_id`` payload field, which is the layout Qdrant recommends for many
tenants: the field gets a keyword index marked ``is_tenant`` so Qdrant
stores each tenant's points together. Every search and delete sends a
``must`` filter on ``tenant_id``, and results are checked again on the way
back, so a missing filter can never return another tenant's text.

Searches also filter on the embedding model stored with each point, so
changing ``EMBEDDING_MODEL`` never mixes vectors from two models; documents
embedded with the old model stop matching until they are ingested again.

The REST calls go through ``httpx`` like the LLM adapters, which keeps the
dependency set small and lets tests replace the transport. Checked against
Qdrant 1.20.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import httpx

from app.core.tenancy import validate_tenant_id

from .vector_store import ChunkRecord, ScoredChunk, VectorStoreError

logger = logging.getLogger(__name__)

_UPSERT_BATCH = 64


def _match(key: str, value: str) -> dict[str, Any]:
    return {"key": key, "match": {"value": value}}


class QdrantVectorStore:
    def __init__(
        self,
        url: str,
        collection: str,
        *,
        api_key: str | None = None,
        timeout: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ):
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._base = url.rstrip("/")
        self.collection = collection
        self._headers = {"api-key": api_key} if api_key else {}
        self._ready_dimension: int | None = None

    async def _call(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        allow: tuple[int, ...] = (),
    ) -> tuple[int, dict[str, Any]]:
        url = f"{self._base}{path}"
        try:
            response = await self._client.request(
                method, url, json=json, params=params, headers=self._headers
            )
        except httpx.HTTPError as exc:
            raise VectorStoreError(f"qdrant is unreachable: {type(exc).__name__}") from exc
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if response.status_code >= 400 and response.status_code not in allow:
            status = body.get("status")
            detail = status.get("error") if isinstance(status, dict) else None
            raise VectorStoreError(
                f"qdrant HTTP {response.status_code}: {str(detail or response.text)[:300]}"
            )
        return response.status_code, body

    async def ping(self) -> None:
        """Raise :class:`VectorStoreError` unless Qdrant answers an
        authenticated request. ``/readyz`` would not do: Qdrant serves it
        without the API key, so a wrong key would still look ready."""
        await self._call("GET", "/collections")

    def _path(self, suffix: str = "") -> str:
        return f"/collections/{self.collection}{suffix}"

    async def ensure_collection(self, dimension: int) -> None:
        if self._ready_dimension == dimension:
            return
        status, body = await self._call("GET", self._path(), allow=(404,))
        if status == 404:
            status, _ = await self._call(
                "PUT",
                self._path(),
                json={"vectors": {"size": dimension, "distance": "Cosine"}},
                allow=(409,),  # created by a concurrent call
            )
            if status == 409:
                status, body = await self._call("GET", self._path())
            else:
                logger.info("qdrant collection created name=%s size=%d", self.collection, dimension)
                body = {}
        if body:
            self._check_dimension(body, dimension)
        # Idempotent: creating an index that exists is accepted by Qdrant.
        await self._call(
            "PUT",
            self._path("/index"),
            params={"wait": "true"},
            json={
                "field_name": "tenant_id",
                "field_schema": {"type": "keyword", "is_tenant": True},
            },
        )
        await self._call(
            "PUT",
            self._path("/index"),
            params={"wait": "true"},
            json={"field_name": "document_id", "field_schema": "keyword"},
        )
        self._ready_dimension = dimension

    def _check_dimension(self, body: dict[str, Any], dimension: int) -> None:
        try:
            size = body["result"]["config"]["params"]["vectors"]["size"]
        except (KeyError, TypeError) as exc:
            raise VectorStoreError(
                f"collection {self.collection!r} does not use a single unnamed vector"
            ) from exc
        if size != dimension:
            raise VectorStoreError(
                f"collection {self.collection!r} holds vectors of size {size}, but the "
                f"embedding model produces {dimension}: use another QDRANT_COLLECTION"
            )

    async def upsert(self, records: Sequence[ChunkRecord]) -> None:
        for record in records:
            validate_tenant_id(record.tenant_id)
        for start in range(0, len(records), _UPSERT_BATCH):
            batch = records[start : start + _UPSERT_BATCH]
            await self._call(
                "PUT",
                self._path("/points"),
                params={"wait": "true"},
                json={
                    "points": [
                        {"id": r.id, "vector": r.vector, "payload": r.payload()} for r in batch
                    ]
                },
            )

    async def search(
        self,
        *,
        tenant_id: str,
        vector: Sequence[float],
        embedding_model: str,
        limit: int,
        min_score: float | None = None,
    ) -> list[ScoredChunk]:
        validate_tenant_id(tenant_id)
        query: dict[str, Any] = {
            "query": list(vector),
            "filter": {
                "must": [_match("tenant_id", tenant_id), _match("embedding_model", embedding_model)]
            },
            "limit": limit,
            "with_payload": True,
        }
        if min_score is not None:
            query["score_threshold"] = min_score
        status, body = await self._call(
            "POST", self._path("/points/query"), json=query, allow=(404,)
        )
        if status == 404:  # nothing has been ingested yet
            return []
        try:
            points = body["result"]["points"]
        except (KeyError, TypeError) as exc:
            raise VectorStoreError("qdrant query response has no result.points") from exc

        results: list[ScoredChunk] = []
        for point in points:
            payload = point.get("payload") or {}
            if payload.get("tenant_id") != tenant_id:
                # Defence in depth: never hand out another tenant's text.
                logger.error("qdrant returned a point of another tenant; dropped")
                continue
            try:
                results.append(
                    ScoredChunk(
                        id=str(point["id"]),
                        score=point["score"],
                        **{k: payload[k] for k in _PAYLOAD_FIELDS},
                    )
                )
            except (KeyError, ValueError):
                logger.warning("qdrant point with an incomplete payload skipped")
        return results

    async def delete_document(self, *, tenant_id: str, document_id: str) -> None:
        validate_tenant_id(tenant_id)
        await self._call(
            "POST",
            self._path("/points/delete"),
            params={"wait": "true"},
            json={
                "filter": {
                    "must": [_match("tenant_id", tenant_id), _match("document_id", document_id)]
                }
            },
            allow=(404,),  # no collection: nothing to delete
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


_PAYLOAD_FIELDS = ("tenant_id", "document_id", "filename", "page", "chunk_index", "text")
