"""Endpoints Slack calls: events (mentions) and interactions (approval buttons).

Mounted with the runs API; each answers ``404`` unless its Slack feature is
configured (``SLACK_EVENTS_ENABLED``, ``SLACK_APPROVALS_CHANNEL``). They do
not use the API key: every request must carry a valid Slack signature
(``SLACK_SIGNING_SECRET``) no older than five minutes, else ``401``.

Slack expects an answer within three seconds, so the work (starting a run,
running an approved tool) happens after the response.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response, status

from app.integrations.slack import SlackIntegration, verify

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/integrations/slack", tags=["slack"])

MAX_BODY_BYTES = 1_000_000


def _integration(request: Request) -> SlackIntegration | None:
    return getattr(request.app.state, "slack", None)


async def _verified_body(request: Request, integration: SlackIntegration) -> bytes:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "body too large")
    if not verify(
        integration.signing_secret,
        request.headers.get("x-slack-request-timestamp"),
        request.headers.get("x-slack-signature"),
        body,
    ):
        logger.warning("slack request with an invalid signature path=%s", request.url.path)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid Slack signature")
    return body


@router.post("/events", response_model=None)
async def slack_events(request: Request, background: BackgroundTasks) -> Any:
    integration = _integration(request)
    if integration is None or integration.events is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Slack events are not enabled")
    body = await _verified_body(request, integration)
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "body is not JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "body is not a JSON object")
    if payload.get("type") == "url_verification":
        return {"challenge": str(payload.get("challenge", ""))}
    background.add_task(integration.events.process, payload)
    return Response(status_code=status.HTTP_200_OK)


@router.post("/interactions", response_model=None)
async def slack_interactions(request: Request, background: BackgroundTasks) -> Any:
    integration = _integration(request)
    if integration is None or integration.interactions is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Slack approvals are not enabled")
    body = await _verified_body(request, integration)
    try:
        raw = parse_qs(body.decode("utf-8"), strict_parsing=True).get("payload", [""])[0]
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid interaction payload") from None
    if not isinstance(payload, dict):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid interaction payload")
    background.add_task(integration.interactions.process, payload)
    return Response(status_code=status.HTTP_200_OK)
