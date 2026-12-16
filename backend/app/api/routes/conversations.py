"""Conversation memory over HTTP.

Mounted when ``MEMORY_ENABLED=true``. Every request needs the API key and a
tenant (``X-Tenant-ID``). Create a conversation, then start runs with its
``conversation_id`` (``POST /api/v1/runs``): each run receives the recent
messages, and each completed run adds its objective and result.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from app.api.deps import TenantId, get_conversations, require_api_key
from app.memory import Conversation, ConversationMessage, ConversationStore

router = APIRouter(
    prefix="/api/v1/conversations",
    tags=["conversations"],
    dependencies=[Depends(require_api_key)],
)


class ConversationDetail(Conversation):
    messages: list[ConversationMessage]


@router.post("", status_code=status.HTTP_201_CREATED, response_model=Conversation)
async def create_conversation(
    tenant_id: TenantId,
    store: ConversationStore = Depends(get_conversations),  # noqa: B008
) -> Conversation:
    return store.create(tenant_id)


@router.get("", response_model=list[Conversation])
async def list_conversations(
    tenant_id: TenantId,
    limit: int = Query(default=50, ge=1, le=200),
    store: ConversationStore = Depends(get_conversations),  # noqa: B008
) -> list[Conversation]:
    return store.list(tenant_id, limit=limit)


@router.get("/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: str,
    tenant_id: TenantId,
    limit: int = Query(default=100, ge=1, le=1000, description="Latest messages to return."),
    store: ConversationStore = Depends(get_conversations),  # noqa: B008
) -> ConversationDetail:
    conversation = store.get(tenant_id, conversation_id)
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    messages = store.messages(tenant_id, conversation_id, limit=limit)
    return ConversationDetail(**conversation.model_dump(), messages=messages)


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: str,
    tenant_id: TenantId,
    store: ConversationStore = Depends(get_conversations),  # noqa: B008
) -> Response:
    if not store.delete(tenant_id, conversation_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
