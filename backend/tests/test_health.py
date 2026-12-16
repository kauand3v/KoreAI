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
