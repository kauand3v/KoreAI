"""Minimal client for the Slack Web API (bot token), over httpx.

Only the methods the integration uses: ``chat.postMessage``, ``chat.update``,
``chat.postEphemeral`` and ``conversations.history``. Slack answers most
errors with HTTP 200 and ``{"ok": false, "error": "<code>"}``; those, rate
limits and network errors are raised as :class:`SlackError`.
"""

from __future__ import annotations

from typing import Any

import httpx

SLACK_API_URL = "https://slack.com/api"


class SlackError(Exception):
    def __init__(self, code: str, message: str | None = None):
        self.code = code
        super().__init__(message or f"Slack API error: {code}")


def escape(text: str) -> str:
    """Escape ``&``, ``<`` and ``>`` as Slack requires.

    Without it, text written by a model or a tool could produce mentions such
    as ``<!channel>`` or disguised links.
    """
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class SlackClient:
    def __init__(
        self,
        token: str,
        *,
        base_url: str = SLACK_API_URL,
        timeout: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ):
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout, follow_redirects=False)

    async def call(
        self, method: str, payload: dict[str, Any], *, form: bool = False
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._token}"}
        url = f"{self._base_url}/{method}"
        try:
            if form:
                response = await self._client.post(url, data=payload, headers=headers)
            else:
                response = await self._client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException:
            raise SlackError("timeout", f"Slack {method} timed out") from None
        except httpx.HTTPError as exc:
            raise SlackError(
                "network_error", f"network error calling Slack {method}: {exc}"
            ) from None
        if response.status_code == 429:
            retry = response.headers.get("retry-after", "?")
            raise SlackError("ratelimited", f"Slack rate limit on {method}; retry after {retry}s")
        if response.status_code >= 400:
            raise SlackError("http_error", f"Slack {method} answered HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            raise SlackError("invalid_response", f"Slack {method} returned invalid JSON") from None
        if not isinstance(data, dict):
            raise SlackError("invalid_response", f"Slack {method} returned invalid JSON")
        if not data.get("ok"):
            raise SlackError(str(data.get("error") or "unknown_error"))
        return data

    async def post_message(
        self,
        channel: str,
        text: str,
        *,
        thread_ts: str | None = None,
        blocks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "channel": channel,
            "text": text,
            "unfurl_links": False,
            "unfurl_media": False,
        }
        if thread_ts:
            payload["thread_ts"] = thread_ts
        if blocks:
            payload["blocks"] = blocks
        data = await self.call("chat.postMessage", payload)
        return {"channel": data.get("channel", channel), "ts": data.get("ts")}

    async def update_message(
        self, channel: str, ts: str, text: str, *, blocks: list[dict[str, Any]] | None = None
    ) -> None:
        payload: dict[str, Any] = {"channel": channel, "ts": ts, "text": text}
        payload["blocks"] = blocks or []
        await self.call("chat.update", payload)

    async def post_ephemeral(self, channel: str, user: str, text: str) -> None:
        await self.call("chat.postEphemeral", {"channel": channel, "user": user, "text": text})

    async def history(self, channel: str, limit: int) -> list[dict[str, Any]]:
        data = await self.call(
            "conversations.history", {"channel": channel, "limit": str(limit)}, form=True
        )
        messages = data.get("messages")
        return [m for m in messages if isinstance(m, dict)] if isinstance(messages, list) else []

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
