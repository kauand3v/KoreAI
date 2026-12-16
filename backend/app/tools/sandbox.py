"""``sandbox.run_python``: the tool that runs code, always in the isolated sandbox.

The tool is a ``read`` tool: the code runs in a throwaway container with no
network and no host files (see :mod:`app.security.sandbox`), so it cannot
change an external system. Like every tool it goes through the tool
executor: only agents granted it in the tools file can call it, the Guardian
checks the code before it runs and the output before the model sees it, and
``requires_approval`` can put every run behind a human approval.
"""

from __future__ import annotations

from typing import Any

from app.security.sandbox import DockerSandbox, SandboxError, SandboxSettings

from .base import Tool, ToolAccess, ToolError

SANDBOX_CONNECTOR = "sandbox"


class PythonSandboxTool(Tool):
    name = "sandbox.run_python"
    access = ToolAccess.READ

    def __init__(self, sandbox: DockerSandbox):
        self.sandbox = sandbox
        settings = sandbox.settings
        self.description = (
            "Run a short Python 3 program in an isolated sandbox and get what it prints. "
            "No network, no files from outside and nothing is kept after the run; only the "
            f"standard library is available. Time limit {settings.timeout_seconds:g}s, memory "
            f"{settings.memory_mb} MB. Use it for calculations and data processing on data "
            "you already have, and print the results."
        )
        self.input_schema = {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": settings.max_code_chars,
                    "description": "Python 3 source code. Print what you need to see.",
                }
            },
            "required": ["code"],
            "additionalProperties": False,
        }

    async def invoke(self, arguments: dict[str, Any]) -> Any:
        try:
            result = await self.sandbox.run_python(arguments["code"])
        except SandboxError as exc:
            raise ToolError(str(exc)) from None
        return result.model_dump(exclude={"duration_ms"})


def sandbox_tools(settings: SandboxSettings, sandbox: DockerSandbox | None = None) -> list[Tool]:
    """The sandbox tool when ``SANDBOX_ENABLED`` is on, else nothing."""
    if not settings.enabled:
        return []
    return [PythonSandboxTool(sandbox or DockerSandbox(settings))]
