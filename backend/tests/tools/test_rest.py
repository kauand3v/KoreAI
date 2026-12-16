"""REST tools and connectors, with mocked HTTP and a fake DNS resolver."""

import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from app.tools import RestConnector, RestConnectorConfig, ToolAccess, ToolError

TOKEN = "crm-secret-token-123"  # noqa: S105 - fake


def config(**overrides) -> RestConnectorConfig:
    values = {
        "name": "crm",
        "description": "Company CRM",
        "base_url": "https://crm.example.com/api/v1/",
        "auth": {"type": "bearer", "secret_env": "CRM_API_TOKEN"},
        "operations": [
            {
                "name": "find_contacts",
                "description": "Search contacts.",
                "method": "GET",
                "path": "/contacts",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "email": {"type": "string"},
                        "tags": {"type": "array", "items": {"type": "string"}},
                        "active": {"type": "boolean"},
                    },
                },
            },
            {
                "name": "add_note",
                "description": "Add a note.",
                "method": "POST",
                "path": "/contacts/{contact_id}/notes",
                "input_schema": {
                    "type": "object",
                    "properties": {"contact_id": {"type": "string"}, "text": {"type": "string"}},
                    "required": ["contact_id", "text"],
                },
            },
        ],
    }
    return RestConnectorConfig.model_validate(values | overrides)


async def public_resolver(host: str) -> list[str]:
    return ["93.184.216.34"]


async def private_resolver(host: str) -> list[str]:
    return ["10.0.0.5"]


def connector(handler, cfg=None, resolver=public_resolver) -> RestConnector:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)
    return RestConnector(cfg or config(), secret=TOKEN, client=client, resolver=resolver)


def tool(conn: RestConnector, name: str):
    return next(t for t in conn.tools() if t.name == name)


def test_operations_become_tools_with_access_from_the_method():
    conn = connector(lambda r: httpx.Response(200))
    find, add = conn.tools()

    assert (find.name, find.access) == ("crm.find_contacts", ToolAccess.READ)
    assert (add.name, add.access) == ("crm.add_note", ToolAccess.WRITE)
    assert find.description == "Search contacts. (Company CRM)"


def test_get_sends_arguments_as_query_with_credentials():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        return httpx.Response(200, json={"items": [{"id": "c1"}]})

    conn = connector(handler)
    result = asyncio.run(
        tool(conn, "crm.find_contacts").invoke(
            {"email": "a@b.co", "tags": ["x", "y"], "active": True}
        )
    )

    request = seen["request"]
    assert request.method == "GET"
    assert str(request.url) == (
        "https://crm.example.com/api/v1/contacts?email=a%40b.co&tags=x&tags=y&active=true"
    )
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert result == {"status": 200, "body": {"items": [{"id": "c1"}]}}


def test_post_fills_the_path_and_sends_the_rest_as_json():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        return httpx.Response(201, json={"id": "n1"})

    conn = connector(handler)
    result = asyncio.run(
        tool(conn, "crm.add_note").invoke({"contact_id": "a/b c", "text": "hello"})
    )

    request = seen["request"]
    assert request.url.raw_path == b"/api/v1/contacts/a%2Fb%20c/notes"
    assert json.loads(request.content) == {"text": "hello"}
    assert result == {"status": 201, "body": {"id": "n1"}}


@pytest.mark.parametrize("value", ["..", ".", ""])
def test_path_parameters_cannot_traverse(value):
    conn = connector(lambda r: httpx.Response(200))
    with pytest.raises(ToolError, match="invalid value"):
        asyncio.run(tool(conn, "crm.add_note").invoke({"contact_id": value, "text": "x"}))


def test_header_auth_and_static_headers():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = request.headers
        return httpx.Response(200, text="ok")

    cfg = config(
        auth={"type": "header", "header": "X-API-Key", "secret_env": "K"}, headers={"X-Org": "7"}
    )
    conn = connector(handler, cfg)
    result = asyncio.run(tool(conn, "crm.find_contacts").invoke({}))

    assert seen["headers"]["x-api-key"] == TOKEN
    assert seen["headers"]["x-org"] == "7"
    assert "authorization" not in seen["headers"]
    assert result == {"status": 200, "body": "ok"}


def test_private_addresses_are_refused_unless_allowed():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={})

    refused = connector(handler, resolver=private_resolver)
    with pytest.raises(ToolError, match="non-public address"):
        asyncio.run(tool(refused, "crm.find_contacts").invoke({}))
    assert calls == []

    allowed = connector(handler, config(allow_private_network=True), resolver=private_resolver)
    assert asyncio.run(tool(allowed, "crm.find_contacts").invoke({}))["status"] == 200


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (
            httpx.Response(302, headers={"location": "http://169.254.169.254/"}),
            "redirects are not followed",
        ),
        (
            httpx.Response(404, json={"error": "no such contact"}),
            'HTTP 404 from crm: {"error": "no such contact"}',
        ),
        (httpx.Response(500, text=""), "HTTP 500 from crm"),
    ],
)
def test_redirects_and_http_errors_are_tool_errors(response, message):
    conn = connector(lambda r: response)
    with pytest.raises(ToolError) as info:
        asyncio.run(tool(conn, "crm.find_contacts").invoke({}))
    assert str(info.value) == message or message in str(info.value)


def test_responses_are_capped_and_binary_bodies_not_shown():
    big = connector(
        lambda r: httpx.Response(200, content=b"x" * 2000), config(max_response_bytes=1000)
    )
    with pytest.raises(ToolError, match="larger than 1000 bytes"):
        asyncio.run(tool(big, "crm.find_contacts").invoke({}))

    pdf = connector(
        lambda r: httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"})
    )
    result = asyncio.run(tool(pdf, "crm.find_contacts").invoke({}))
    assert result["body"] == "<application/pdf content, 4 bytes, not shown>"


def test_network_errors_are_tool_errors():
    def handler(request):
        raise httpx.ConnectTimeout("slow")

    with pytest.raises(ToolError, match="timed out"):
        asyncio.run(tool(connector(handler), "crm.find_contacts").invoke({}))


def test_secrets_come_from_the_environment():
    with pytest.raises(ValueError, match="needs the environment variable CRM_API_TOKEN"):
        RestConnector.from_env(config(), {})
    conn = RestConnector.from_env(config(), {"CRM_API_TOKEN": TOKEN})
    assert conn._headers["Authorization"] == f"Bearer {TOKEN}"
    asyncio.run(conn.aclose())


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"name": "slack"}, "reserved"),
        ({"base_url": "ftp://x"}, r"http\(s\) URL"),
        ({"base_url": "https://u:p@x.com"}, "credentials"),
        ({"base_url": "http://crm.local"}, "must use https"),
        ({"headers": {"Authorization": "x"}}, "not allowed"),
        ({"auth": {"type": "header", "secret_env": "K"}}, '"header" name'),
        ({"auth": {"type": "bearer", "secret_env": "lower"}}, "environment variable name"),
        ({"operations": []}, "at least 1"),
        ({"surprise": True}, "Extra inputs"),
    ],
)
def test_invalid_connector_configs_are_refused(overrides, message):
    with pytest.raises(ValidationError, match=message):
        config(**overrides)


def test_http_without_credentials_or_with_explicit_opt_in_is_accepted():
    assert config(base_url="http://crm.local", auth=None).base_url == "http://crm.local"
    assert config(base_url="http://crm.local", allow_insecure_http=True).auth is not None


@pytest.mark.parametrize(
    ("operation", "message"),
    [
        ({"path": "contacts"}, "must start with '/'"),
        ({"path": "/c?x=1"}, "no query"),
        ({"path": "/c/{id}"}, "must be a required property"),
        ({"path": "/c/{a-b}"}, "invalid path parameter"),
        ({"input_schema": {"type": "array"}}, '"type": "object"'),
        ({"method": "TRACE"}, "Input should be"),
    ],
)
def test_invalid_operations_are_refused(operation, message):
    base = {"name": "op", "description": "d", "method": "GET", "path": "/x"}
    with pytest.raises(ValidationError, match=message):
        config(operations=[base | operation])


def test_access_can_be_set_explicitly():
    cfg = config(
        operations=[
            {
                "name": "search",
                "description": "d",
                "method": "POST",
                "path": "/search",
                "access": "read",
            }
        ]
    )
    assert cfg.operations[0].effective_access is ToolAccess.READ
