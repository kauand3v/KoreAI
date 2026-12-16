"""A fake Slack Web API (httpx MockTransport): records calls, answers ok."""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx

from app.integrations.slack import SlackClient, SlackSettings

TOKEN = "xoxb-1234-5678-abcdefghijkl"  # noqa: S105 - fake
SECRET = "8f742231b10e8888abcd99yyyzzz85a5"  # noqa: S105 - fake


class FakeSlack:
    def __init__(self, history: list[dict] | None = None, fail: dict[str, str] | None = None):
        self.calls: list[tuple[str, dict]] = []
        self.history = history or []
        self.fail = fail or {}
        self.counter = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        if request.headers.get("content-type", "").startswith("application/json"):
            body = json.loads(request.content)
        else:
            body = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.calls.append((method, body))
        if method in self.fail:
            return httpx.Response(200, json={"ok": False, "error": self.fail[method]})
        if method == "conversations.history":
            return httpx.Response(200, json={"ok": True, "messages": self.history})
        self.counter += 1
        return httpx.Response(
            200, json={"ok": True, "channel": body.get("channel"), "ts": f"100.{self.counter}"}
        )

    def client(self) -> SlackClient:
        return SlackClient(
            TOKEN, client=httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        )

    def sent(self, method: str) -> list[dict]:
        return [body for name, body in self.calls if name == method]


def slack_settings(**overrides) -> SlackSettings:
    values = {
        "bot_token": TOKEN,
        "signing_secret": SECRET,
        "allowed_channels": [{"id": "C0SALES", "name": "sales"}, {"id": "C0SUPPORT"}],
    }
    return SlackSettings.model_validate(values | overrides)
