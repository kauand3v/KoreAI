from datetime import datetime

from app import __version__
from app.observability.middleware import PROCESS_TIME_HEADER


def test_health_returns_ok(client):
    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "koreai-backend"
    assert body["version"] == __version__
    assert body["environment"] == "test"
    datetime.fromisoformat(body["timestamp"])


def test_health_reports_request_duration(client):
    response = client.get("/health")

    assert float(response.headers[PROCESS_TIME_HEADER]) >= 0


def test_unknown_route_returns_404(client):
    assert client.get("/does-not-exist").status_code == 404


def test_openapi_schema_lists_health(client):
    schema = client.get("/openapi.json").json()

    assert "/health" in schema["paths"]


def test_request_log_escapes_control_characters(client, caplog):
    caplog.set_level("INFO", logger="koreai.http")

    client.get("/a%1B[31mred%0D%0Afake")

    [message] = [r.getMessage() for r in caplog.records if r.name == "koreai.http"]
    assert "\x1b" not in message
    assert "\n" not in message and "\r" not in message
    assert "\\x1b" in message


def test_request_log_keeps_encoded_query_and_fragment_characters(client, caplog):
    caplog.set_level("INFO", logger="koreai.http")

    client.get("/a%3Fb%09c%23d")

    [message] = [r.getMessage() for r in caplog.records if r.name == "koreai.http"]
    assert "/a?b\\tc#d" in message
