"""REST API tools and connectors to external business applications.

A **connector** is one external application reached over its REST API (a
CRM, a document service, a developer tool, an internal business system):
a base URL, optional credentials and the operations agents may use. Each
**operation** is one tool, ``<connector>.<operation>``, with a fixed HTTP
method, a path template and a JSON Schema for its arguments.

Connectors are declared by the operator in the tools configuration file
(see :mod:`app.tools.config`); nothing here is specific to one vendor.

What a model controls, and what it does not:

- The model only chooses **arguments**, validated against the schema.
  Arguments named in the path template (``/contacts/{contact_id}``) are
  percent-encoded, ``/`` included, and ``.`` / ``..`` are refused, so they
  cannot leave the configured path or host. For ``GET`` and ``DELETE`` the
  other arguments become the query string; for ``POST``, ``PUT`` and
  ``PATCH`` they become the JSON body.
- Host, method, path and credentials come from the configuration only.
  Credentials are read from the environment variable the configuration
  names, at startup, and are never shown to the model or logged.
- The host must resolve to public addresses unless the connector sets
  ``allow_private_network`` (for applications on the internal network).
  Credentials are only sent over ``https`` unless ``allow_insecure_http``.
- Redirects are not followed, responses are capped at
  ``max_response_bytes`` and each request has a timeout.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import __version__
from app.core.net import Resolver, UnsafeHostError, ensure_public_host, system_resolver
from app.security.secrets import read_secret

from .base import NAME_PART_PATTERN, Tool, ToolAccess, ToolError, tool_name
from .schema import EMPTY_OBJECT_SCHEMA, check_schema

_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
_PARAMETER_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_RESERVED_HEADERS = {"authorization", "cookie", "proxy-authorization", "host", "content-length"}
_BODY_METHODS = {"POST", "PUT", "PATCH"}
_ERROR_EXCERPT = 300
#: Connector names used by built-in integrations.
RESERVED_CONNECTORS = {"slack", "sandbox"}

HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]


class RestAuth(BaseModel):
    """Credentials sent with every request of a connector.

    ``bearer``: ``Authorization: Bearer <secret>``. ``header``: ``<header>: <secret>``
    (for example ``X-API-Key``). The secret is read from the environment variable
    ``secret_env``, or from the file named by ``<secret_env>_FILE``.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["bearer", "header"]
    secret_env: str
    header: str | None = None

    @field_validator("secret_env")
    @classmethod
    def _env_name(cls, value: str) -> str:
        if not _ENV_NAME.fullmatch(value):
            raise ValueError("secret_env must be an environment variable name (A-Z, 0-9, _)")
        return value

    @model_validator(mode="after")
    def _header(self) -> RestAuth:
        if self.type == "header":
            if not self.header or not _HEADER_NAME.fullmatch(self.header):
                raise ValueError('auth type "header" needs a valid "header" name')
            if self.header.lower() in _RESERVED_HEADERS - {"authorization"}:
                raise ValueError(f"header {self.header!r} cannot carry credentials")
        elif self.header is not None:
            raise ValueError('"header" is only used with auth type "header"')
        return self


class RestOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=NAME_PART_PATTERN)
    description: str = Field(min_length=1)
    method: HttpMethod
    path: str
    #: Default: ``read`` for GET, ``write`` for every other method.
    access: ToolAccess | None = None
    input_schema: dict[str, Any] = Field(default_factory=lambda: dict(EMPTY_OBJECT_SCHEMA))

    @property
    def effective_access(self) -> ToolAccess:
        if self.access is not None:
            return self.access
        return ToolAccess.READ if self.method == "GET" else ToolAccess.WRITE

    @property
    def path_parameters(self) -> list[str]:
        return _PLACEHOLDER.findall(self.path)

    @model_validator(mode="after")
    def _check(self) -> RestOperation:
        if not self.path.startswith("/") or "?" in self.path or "#" in self.path:
            raise ValueError(f"operation {self.name!r}: path must start with '/' and have no query")
        check_schema(self.input_schema)
        properties = self.input_schema.get("properties", {})
        required = set(self.input_schema.get("required", []))
        for parameter in self.path_parameters:
            if not _PARAMETER_NAME.fullmatch(parameter):
                raise ValueError(f"operation {self.name!r}: invalid path parameter {parameter!r}")
            if parameter not in properties or parameter not in required:
                raise ValueError(
                    f"operation {self.name!r}: path parameter {parameter!r} must be a required "
                    "property of input_schema"
                )
        return self


class RestConnectorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=NAME_PART_PATTERN)
    type: Literal["rest"] = "rest"
    description: str = ""
    base_url: str
    auth: RestAuth | None = None
    #: Static, non-secret headers sent with every request.
    headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    max_response_bytes: int = Field(default=1_000_000, gt=0, le=20_000_000)
    allow_private_network: bool = False
    allow_insecure_http: bool = False
    operations: list[RestOperation] = Field(min_length=1)

    @field_validator("name")
    @classmethod
    def _not_reserved(cls, value: str) -> str:
        if value in RESERVED_CONNECTORS:
            raise ValueError(f"connector name {value!r} is reserved for a built-in integration")
        return value

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("base_url must be an http(s) URL with a host")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("base_url must not contain credentials, a query or a fragment")
        return value.rstrip("/")

    @field_validator("headers")
    @classmethod
    def _headers(cls, headers: dict[str, str]) -> dict[str, str]:
        for name, value in headers.items():
            if not _HEADER_NAME.fullmatch(name) or name.lower() in _RESERVED_HEADERS:
                raise ValueError(f"header {name!r} is not allowed (use auth for credentials)")
            if "\n" in value or "\r" in value:
                raise ValueError(f"header {name!r} has an invalid value")
        return headers

    @model_validator(mode="after")
    def _check(self) -> RestConnectorConfig:
        names = [op.name for op in self.operations]
        if duplicates := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(f"connector {self.name!r}: duplicate operations {duplicates}")
        if self.auth is not None:
            if urlsplit(self.base_url).scheme != "https" and not self.allow_insecure_http:
                raise ValueError(
                    f"connector {self.name!r} sends credentials: base_url must use https "
                    "(or set allow_insecure_http)"
                )
            if self.auth.header and self.auth.header.lower() in {h.lower() for h in self.headers}:
                raise ValueError(f"connector {self.name!r}: auth header also in headers")
        return self


class RestConnector:
    """A configured REST application: shared client, credentials and operations."""

    def __init__(
        self,
        config: RestConnectorConfig,
        *,
        secret: str | None = None,
        client: httpx.AsyncClient | None = None,
        resolver: Resolver = system_resolver,
    ):
        if config.auth is not None and not secret:
            raise ValueError(f"connector {config.name!r} needs a secret ({config.auth.secret_env})")
        self.config = config
        self._resolve = resolver
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=config.timeout_seconds, follow_redirects=False
        )
        self._headers = {
            "Accept": "application/json",
            "User-Agent": f"koreai-backend/{__version__}",
            **config.headers,
        }
        if config.auth is not None and secret:
            if config.auth.type == "bearer":
                self._headers["Authorization"] = f"Bearer {secret}"
            else:
                self._headers[config.auth.header or ""] = secret

    @classmethod
    def from_env(
        cls,
        config: RestConnectorConfig,
        env: Mapping[str, str],
        *,
        client: httpx.AsyncClient | None = None,
        resolver: Resolver = system_resolver,
    ) -> RestConnector:
        secret = None
        if config.auth is not None:
            secret = read_secret(config.auth.secret_env, env)
            if not secret:
                raise ValueError(
                    f"connector {config.name!r} needs the environment variable "
                    f"{config.auth.secret_env} (or {config.auth.secret_env}_FILE)"
                )
        return cls(config, secret=secret, client=client, resolver=resolver)

    def tools(self) -> list[RestOperationTool]:
        return [RestOperationTool(self, op) for op in self.config.operations]

    def build_request(
        self, operation: RestOperation, arguments: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """``(url, httpx keyword arguments)`` for a call with ``arguments``."""
        path = operation.path
        placeholders = set(operation.path_parameters)
        for name in operation.path_parameters:
            value = arguments.get(name)
            if isinstance(value, (dict, list)) or value is None:
                raise ToolError(f"path parameter {name!r} must be a single value")
            text = _scalar(value)
            if text in ("", ".", ".."):
                raise ToolError(f"path parameter {name!r} has an invalid value")
            path = path.replace("{" + name + "}", quote(text, safe=""))
        rest = {k: v for k, v in arguments.items() if k not in placeholders}
        url = self.config.base_url + path
        if operation.method in _BODY_METHODS:
            return url, {"json": rest}
        params: list[tuple[str, str]] = []
        for key, value in rest.items():
            values = value if isinstance(value, list) else [value]
            for item in values:
                if item is None:
                    continue
                if isinstance(item, (dict, list)):
                    raise ToolError(f"query parameter {key!r} must be a value or a list of values")
                params.append((key, _scalar(item)))
        return url, {"params": params}

    async def request(self, operation: RestOperation, arguments: dict[str, Any]) -> dict[str, Any]:
        url, extra = self.build_request(operation, arguments)
        host = urlsplit(self.config.base_url).hostname or ""
        if not self.config.allow_private_network:
            try:
                await ensure_public_host(host, self._resolve)
            except UnsafeHostError as exc:
                raise ToolError(str(exc)) from None
        try:
            async with self._client.stream(
                operation.method, url, headers=self._headers, **extra
            ) as response:
                body = await self._read_limited(response)
        except httpx.TimeoutException:
            raise ToolError(f"request to {self.config.name} timed out") from None
        except httpx.HTTPError as exc:
            raise ToolError(f"network error calling {self.config.name}: {exc}") from None

        status = response.status_code
        if 300 <= status < 400:
            raise ToolError(f"HTTP {status} from {self.config.name}: redirects are not followed")
        content = _decode_body(response, body)
        if status >= 400:
            excerpt = content if isinstance(content, str) else _compact(content)
            excerpt = " ".join(str(excerpt).split())[:_ERROR_EXCERPT]
            raise ToolError(f"HTTP {status} from {self.config.name}: {excerpt}".rstrip(": "))
        return {"status": status, "body": content}

    async def _read_limited(self, response: httpx.Response) -> bytes:
        limit = self.config.max_response_bytes
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > limit:
                raise ToolError(f"response from {self.config.name} is larger than {limit} bytes")
            chunks.append(chunk)
        return b"".join(chunks)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _decode_body(response: httpx.Response, body: bytes) -> Any:
    content_type = response.headers.get("content-type", "").lower()
    if not body:
        return None
    if "json" in content_type:
        try:
            return json.loads(body)
        except ValueError:
            return body.decode(response.encoding or "utf-8", errors="replace")
    if content_type.startswith("text/") or not content_type:
        return body.decode(response.encoding or "utf-8", errors="replace")
    return f"<{content_type} content, {len(body)} bytes, not shown>"


class RestOperationTool(Tool):
    """One operation of a REST connector."""

    def __init__(self, connector: RestConnector, operation: RestOperation):
        self.connector_config = connector.config
        self._connector = connector
        self._operation = operation
        self.name = tool_name(connector.config.name, operation.name)
        description = operation.description.strip()
        if connector.config.description.strip():
            description = f"{description} ({connector.config.description.strip()})"
        self.description = description
        self.input_schema = operation.input_schema
        self.access = operation.effective_access

    async def invoke(self, arguments: dict[str, Any]) -> Any:
        return await self._connector.request(self._operation, arguments)
