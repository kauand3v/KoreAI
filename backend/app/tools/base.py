"""What a tool is, and the record kept of every call.

A :class:`Tool` is one action on an external system: a name, a description
for the model, a JSON Schema for its arguments and an access level. Tools do
not decide who may call them or whether a human must approve the call: the
:class:`~app.tools.executor.ToolExecutor` does, for every call, so every tool
goes through the same execution boundary.

Tool names are ``<connector>.<operation>``, for example ``crm.find_contact``
or ``slack.post_message``. Models see them as ``crm__find_contact``, because
provider APIs do not accept dots in function names.
"""

from __future__ import annotations

import json
import re
import uuid
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

#: One part of a tool name: a connector or an operation.
NAME_PART_PATTERN = r"^[a-z][a-z0-9_]{0,29}$"
_NAME_PART = re.compile(NAME_PART_PATTERN)


def tool_name(connector: str, operation: str) -> str:
    """``<connector>.<operation>``, after checking both parts."""
    for kind, part in (("connector", connector), ("operation", operation)):
        if not _NAME_PART.fullmatch(part):
            raise ValueError(
                f"invalid {kind} name {part!r}: 1-30 characters, lower-case letters, "
                "digits and '_', starting with a letter"
            )
    return f"{connector}.{operation}"


def model_name(name: str) -> str:
    """The name a model sees for tool ``name`` (``crm.find`` -> ``crm__find``)."""
    return name.replace(".", "__")


class ToolAccess(StrEnum):
    #: Reads data and changes nothing.
    READ = "read"
    #: Changes something in an external system (sends, creates, updates, deletes).
    WRITE = "write"


class ToolError(Exception):
    """The tool ran but could not complete: HTTP error, refused request, bad response.

    The message is shown to the model, so it must not contain secrets.
    """


class Tool(ABC):
    """Base class of every tool.

    Subclasses set :attr:`name`, :attr:`description`, :attr:`input_schema`
    (a JSON Schema object) and :attr:`access`, and implement :meth:`invoke`,
    which receives arguments already validated against the schema and returns
    a JSON-serialisable result, or raises :class:`ToolError`.
    """

    name: str
    description: str
    input_schema: dict[str, Any]
    access: ToolAccess
    #: Tenant whose data the tool reaches (e.g. Slack with ``SLACK_TENANT_ID``).
    #: When set, only runs of that tenant may call it; ``None``: any tenant.
    tenant_id: str | None = None

    @property
    def connector(self) -> str:
        return self.name.partition(".")[0]

    @abstractmethod
    async def invoke(self, arguments: dict[str, Any]) -> Any:
        """Run the action and return its result."""

    async def aclose(self) -> None:
        """Release network resources. Default: nothing to release."""
        return None


class ToolContext(BaseModel):
    """Who is calling a tool, and for which run and task."""

    agent: str
    run_id: str | None = None
    task_id: str | None = None
    tenant_id: str | None = None


class ToolCallStatus(StrEnum):
    #: The tool ran and returned a result.
    EXECUTED = "executed"
    #: The tool ran (or started) and failed; the action may or may not have happened.
    FAILED = "failed"
    #: The call was refused before running: unknown or not permitted tool,
    #: invalid arguments, blocked by the Guardian, call limit reached.
    DENIED = "denied"
    #: Not run: held until a human approves it (see ``approval_id``).
    PENDING_APPROVAL = "pending_approval"


def _now() -> datetime:
    return datetime.now(UTC)


class ToolCallRecord(BaseModel):
    """One tool call made by an agent, as stored with its task."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    #: True when the arguments were not stored because the Guardian blocked them.
    arguments_withheld: bool = False
    status: ToolCallStatus
    #: The result as given to the model (JSON text, possibly truncated).
    result: str | None = None
    #: True when the tool ran but the Guardian kept its result from the model.
    result_withheld: bool = False
    error: str | None = None
    approval_id: str | None = None
    started_at: datetime = Field(default_factory=_now)
    finished_at: datetime | None = None

    def for_model(self) -> str:
        """The content of the ``tool`` message that answers this call."""
        payload: dict[str, Any] = {"status": self.status.value}
        if self.status is ToolCallStatus.PENDING_APPROVAL:
            payload["approval_id"] = self.approval_id
            payload["note"] = (
                "Held for human approval. The action has NOT been done. Do not claim it was "
                "done; say that it awaits approval."
            )
        if self.result is not None:
            payload["result"] = self.result
        if self.error is not None:
            payload["error"] = self.error
        return json.dumps(payload, ensure_ascii=False)
