"""End to end: the real server over HTTP, with every external system faked.

The app runs under uvicorn on a local port with the production wiring
(``default_services``): SQLite, API keys created with the operator CLI, the
tools file, task memory, cost tracking. The model provider is a fake Ollama
server and the CRM is a fake REST server, both local HTTP servers, so the
test exercises the real HTTP clients, tool calls and approvals without any
outside network.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import uvicorn

from app.core.config import Settings
from app.main import create_app

BACKEND = Path(__file__).resolve().parents[2]
CRM_TOKEN = "crm-e2e-token-0123456789"  # noqa: S105 - fake CRM credential
METRICS_TOKEN = "m" * 40
PROMPT_TOKENS, COMPLETION_TOKENS = 100, 20


class _Server(ThreadingHTTPServer):
    daemon_threads = True


def _serve(handler: type[BaseHTTPRequestHandler]) -> tuple[_Server, str]:
    server = _Server(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def _reply(handler: BaseHTTPRequestHandler, status: int, body: object) -> None:
    data = json.dumps(body).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


class FakeOllama:
    """Answers ``/api/chat`` like Ollama, by the kind of request.

    Planner: a one-task plan for the analyst. Reviewer: approves. Agents:
    markers in the objective choose the behaviour: ``[note]`` makes the
    analyst call the CRM tool, ``[outage-once]`` answers 503 the first time,
    ``[hang-once]`` hangs the first time (until released).
    """

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.used: set[str] = set()
        self.release = threading.Event()
        self.hanging = threading.Event()
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802 - http.server API
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                status, payload = fake.answer(body)
                _reply(self, status, payload)

        self.server, self.url = _serve(Handler)

    def once(self, marker: str) -> bool:
        with self.lock:
            first = marker not in self.used
            self.used.add(marker)
            return first

    def answer(self, body: dict) -> tuple[int, dict]:
        self.calls.append(body)
        messages = body["messages"]
        system = messages[0]["content"] if messages[0]["role"] == "system" else ""
        text = "\n".join(m["content"] for m in messages)
        tool_calls: list[dict] = []
        if "You are the Planner agent" in system:
            objective = messages[-1]["content"]
            content = json.dumps(
                {
                    "tasks": [
                        {"id": "t1", "agent": "analyst", "instruction": objective, "depends_on": []}
                    ]
                }
            )
        elif "You are the Reviewer agent" in system:
            content = '{"approved": true, "summary": "complete", "issues": []}'
        elif "[outage-once]" in text and self.once("outage"):
            return 503, {"error": "model is loading"}
        else:
            if "[hang-once]" in text and self.once("hang"):
                self.hanging.set()
                self.release.wait(30)
            if "[note]" in text and body.get("tools") and messages[-1]["role"] != "tool":
                content = ""
                tool_calls = [
                    {
                        "function": {
                            "name": "crm__add_note",
                            "arguments": {"contact_id": "c42", "text": "Call back on Monday"},
                        }
                    }
                ]
            elif messages[-1]["role"] == "tool":
                content = "The note for contact c42 is waiting for approval."
            else:
                content = "Analysis complete."
        return 200, {
            "model": body["model"],
            "message": {"role": "assistant", "content": content, "tool_calls": tool_calls},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": PROMPT_TOKENS,
            "eval_count": COMPLETION_TOKENS,
        }


class FakeCRM:
    """A REST CRM that records the notes it is sent."""

    def __init__(self) -> None:
        self.notes: list[tuple[str, str | None, dict]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802 - http.server API
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.notes.append((self.path, self.headers.get("Authorization"), body))
                _reply(self, 201, {"id": f"note-{len(fake.notes)}"})

        self.server, self.url = _serve(Handler)


def tools_file(path: Path, crm_url: str) -> Path:
    config = {
        "connectors": [
            {
                "name": "crm",
                "description": "Company CRM",
                "base_url": crm_url,
                "auth": {"type": "bearer", "secret_env": "CRM_API_TOKEN"},
                "allow_private_network": True,
                "allow_insecure_http": True,
                "operations": [
                    {
                        "name": "add_note",
                        "description": "Add a note to a contact.",
                        "method": "POST",
                        "path": "/contacts/{contact_id}/notes",
                        "input_schema": {
                            "type": "object",
                            "properties": {
                                "contact_id": {"type": "string"},
                                "text": {"type": "string"},
                            },
                            "required": ["contact_id", "text"],
                            "additionalProperties": False,
                        },
                    }
                ],
            }
        ],
        "permissions": {"analyst": ["crm.*"]},
    }
    path.write_text(json.dumps(config))
    return path


def create_key(db: Path, tenant: str, name: str, role: str) -> str:
    """Create a key with the operator CLI, as an operator would."""
    result = subprocess.run(  # noqa: S603 - fixed arguments, our own CLI
        [
            sys.executable,
            "-m",
            "app.security",
            "--db",
            str(db),
            "keys",
            "create",
            "--tenant",
            tenant,
            "--name",
            name,
            "--role",
            role,
        ],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert f"Created {role} key" in result.stdout
    return result.stdout.strip().splitlines()[-1]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Stack:
    def __init__(self, url: str, keys: dict[str, str], ollama: FakeOllama, crm: FakeCRM):
        self.url, self.keys, self.ollama, self.crm = url, keys, ollama, crm
        self.http = httpx.Client(base_url=url, timeout=10)

    def call(self, method: str, path: str, role: str, **kwargs) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.keys[role]}"}
        return self.http.request(method, path, headers=headers, **kwargs)

    def start(self, objective: str, role: str = "admin", **body) -> dict:
        response = self.call("POST", "/api/v1/runs", role, json={"objective": objective, **body})
        assert response.status_code == 202, response.text
        return response.json()

    def wait(self, run_id: str, statuses=("completed", "failed", "cancelled")) -> dict:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            run = self.call("GET", f"/api/v1/runs/{run_id}", "viewer").json()
            if run["status"] in statuses:
                return run
            time.sleep(0.02)
        raise AssertionError(f"run {run_id} stayed {run['status']}")


@pytest.fixture(scope="module")
def stack(tmp_path_factory) -> Iterator[Stack]:
    tmp = tmp_path_factory.mktemp("e2e")
    db = tmp / "koreai.db"
    ollama, crm = FakeOllama(), FakeCRM()
    env = {
        "DEFAULT_MODEL": "ollama/fake-llm",
        "OLLAMA_BASE_URL": ollama.url,
        "TOOLS_CONFIG_PATH": str(tools_file(tmp / "tools.json", crm.url)),
        "CRM_API_TOKEN": CRM_TOKEN,
        "LLM_PRICES": json.dumps({"ollama/*": {"input": 1.0, "output": 2.0}}),
        "AGENT_TASK_RETRY_BACKOFF_SECONDS": "0",
    }
    keys = {
        role: create_key(db, "acme", f"{role}-user", role)
        for role in ("admin", "approver", "member", "viewer")
    }
    with pytest.MonkeyPatch.context() as mp:
        for name in list(os.environ):
            if re.match(r"^(SLACK_|QDRANT_|BROWSER_|SANDBOX_|TENANT_PERMISSIONS_PATH$)", name):
                mp.delenv(name)
        for name, value in env.items():
            mp.setenv(name, value)
        settings = Settings(
            _env_file=None,
            environment="test",
            runs_api_enabled=True,
            auth_mode="api_keys",
            sqlite_path=str(db),
            memory_enabled=True,
            tools_enabled=True,
            metrics_enabled=True,
            metrics_token=METRICS_TOKEN,
        )
        port = free_port()
        server = uvicorn.Server(
            uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="warning")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 15
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
            time.sleep(0.02)
        stack = Stack(f"http://127.0.0.1:{port}", keys, ollama, crm)
        try:
            yield stack
        finally:
            ollama.release.set()
            server.should_exit = True
            thread.join(15)
            stack.http.close()
            ollama.server.shutdown()
            crm.server.shutdown()


def test_the_server_is_healthy_and_requires_a_key(stack):
    assert stack.http.get("/health").status_code == 200
    assert stack.http.get("/api/v1/runs").status_code == 401
    assert stack.call("GET", "/api/v1/runs", "viewer").status_code == 200
    assert stack.call("POST", "/api/v1/runs", "viewer", json={"objective": "o"}).status_code == 403


def test_a_planned_run_with_a_tool_call_approval_cost_and_trace(stack):
    run = stack.start("Record a follow-up for contact c42 [note]")
    run = stack.wait(run["id"])

    # Planned by the (fake) model, executed by the analyst, approved by the Reviewer.
    assert run["status"] == "completed", run["error"]
    assert run["output"] == "The note for contact c42 is waiting for approval."
    assert run["review"]["verdict"]["approved"] is True
    (task,) = run["tasks"]
    (call,) = task["tool_calls"]
    assert (call["tool"], call["status"]) == ("crm.add_note", "pending_approval")
    assert run["approval_requests"] == [call["approval_id"]]
    assert stack.crm.notes == []  # nothing is done before a human approves

    # A member cannot approve; an approver can, and the tool then runs.
    approval_id = call["approval_id"]
    path = f"/api/v1/approvals/{approval_id}/approve"
    assert stack.call("POST", path, "member").status_code == 403
    approved = stack.call("POST", path, "approver")
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "executed"
    # The path parameter goes in the URL, the rest in the body; the token from the env.
    assert stack.crm.notes == [
        ("/contacts/c42/notes", f"Bearer {CRM_TOKEN}", {"text": "Call back on Monday"})
    ]

    # Planning, two agent turns (tool call, answer) and the review: 4 priced calls.
    assert run["cost"]["priced_calls"] == 4 and run["cost"]["unpriced_calls"] == 0
    expected = 4 * (PROMPT_TOKENS * 1.0 + COMPLETION_TOKENS * 2.0) / 1_000_000
    assert run["cost"]["amount"] == pytest.approx(expected)
    usage = stack.call("GET", "/api/v1/usage", "admin").json()
    assert usage["currency"] == "USD" and usage["total"]["calls"] >= 4
    assert [g["key"] for g in usage["groups"]] == ["ollama/fake-llm"]
    assert stack.call("GET", "/api/v1/usage", "approver").status_code == 403

    trace = stack.call("GET", f"/api/v1/runs/{run['id']}/trace", "viewer").json()
    names = {span["name"] for span in trace["spans"]}
    assert {"run", "plan", "task", "llm.chat", "tool.call", "review"} <= names

    actions = {e["action"] for e in stack.call("GET", "/api/v1/audit", "admin").json()}
    assert {
        "api_key.created",
        "run.created",
        "tool.called",
        "approval.approved",
        "access.denied",
    } <= actions


def test_a_provider_outage_is_retried(stack):
    run = stack.wait(stack.start("Summarise the pipeline [outage-once]", agent="analyst")["id"])

    assert run["status"] == "completed", run["error"]
    (task,) = run["tasks"]
    assert task["attempts"] == 2 and "503" in task["retry_errors"][0]


def test_cancel_a_hanging_run_then_resume_it(stack):
    run = stack.start("Draft the quarterly report [hang-once]", role="member", agent="analyst")
    assert stack.ollama.hanging.wait(10)  # the analyst's model call is in flight

    assert stack.call("POST", f"/api/v1/runs/{run['id']}/cancel", "viewer").status_code == 403
    cancelled = stack.call("POST", f"/api/v1/runs/{run['id']}/cancel", "member")
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    member_id = body["created_by"]
    assert body["status"] == "cancelled" and body["error"] == f"cancelled by {member_id}"

    resumed = stack.call("POST", f"/api/v1/runs/{run['id']}/resume", "member")
    assert resumed.status_code == 202, resumed.text
    done = stack.wait(resumed.json()["id"])
    assert done["status"] == "completed" and done["resumed_from"] == run["id"]
    assert stack.call("GET", f"/api/v1/runs/{run['id']}", "viewer").json()["status"] == (
        "cancelled"
    )

    actions = [
        (e["action"], e["actor"])
        for e in stack.call("GET", "/api/v1/audit", "admin").json()
        if e["action"] in ("run.cancelled", "run.resumed")
    ]
    assert ("run.cancelled", member_id) in actions and ("run.resumed", member_id) in actions


def test_metrics_count_what_happened(stack):
    response = stack.http.get("/metrics", headers={"Authorization": f"Bearer {METRICS_TOKEN}"})
    assert response.status_code == 200
    text = response.text
    assert 'koreai_runs_total{status="completed"}' in text
    assert 'koreai_llm_cost_total{model="fake-llm",provider="ollama"}' in text
    assert 'koreai_auth_failures_total{reason="forbidden"}' in text
