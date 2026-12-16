"""Guardian agent: policy and security checks on the agent runtime.

The Guardian is rule-based on purpose. It does not call an LLM, so its
decisions are predictable, cost nothing and cannot be talked out of a rule
by prompt injection. It checks:

- **Objectives**, before planning: length limit and operator-defined blocked
  patterns. A blocked objective never reaches a model.
- **Task outputs**, before they are passed to other agents or returned:
  credentials and private keys (so a secret that shows up in an answer is
  not forwarded to another provider or stored in a run) and the same
  blocked patterns.
- **Tool data** (Phase 4), through :meth:`GuardianAgent.check_tool_data`:
  the arguments of every tool call before it runs or is held for approval
  (so an agent cannot send a credential it saw to an external system), and
  every tool result before the model sees it. Same rules as outputs.

Tool permissions and human approval are enforced by the tool executor
(:mod:`app.tools`); tenant-aware policies belong to Phase 5.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, Field, field_validator

# Credential formats with a distinctive shape, so false positives are rare.
SECRET_PATTERNS: dict[str, re.Pattern[str]] = {
    "private key": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "GitHub token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})\b"),
    "OpenAI API key": re.compile(r"\bsk-(?!ant-)(?:proj-|svcacct-)?[A-Za-z0-9_-]{32,}\b"),
    "Anthropic API key": re.compile(r"\bsk-ant-[A-Za-z0-9_-]{32,}\b"),
    "Slack token": re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
}


_Target = Literal["objective", "output", "tool_arguments", "tool_result"]
_NOUNS: dict[str, str] = {
    "objective": "objective",
    "output": "output",
    "tool_arguments": "tool call",
    "tool_result": "tool result",
}


class GuardianFinding(BaseModel):
    """One rule that matched. Every finding blocks; it never contains the matched text."""

    rule: str
    target: _Target
    detail: str
    task_id: str | None = None


class GuardianPolicy(BaseModel):
    max_objective_chars: int = Field(default=20_000, gt=0)
    blocked_patterns: list[str] = Field(default_factory=list)
    detect_secrets: bool = True

    @field_validator("blocked_patterns")
    @classmethod
    def _compile(cls, patterns: list[str]) -> list[str]:
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"invalid blocked pattern {pattern!r}: {exc}") from exc
        return patterns

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> GuardianPolicy:
        """Read ``GUARDIAN_MAX_OBJECTIVE_CHARS``, ``GUARDIAN_BLOCKED_PATTERNS``
        (a JSON list of regular expressions) and ``GUARDIAN_DETECT_SECRETS``."""
        env = os.environ if env is None else env
        values: dict[str, object] = {}
        if raw := env.get("GUARDIAN_MAX_OBJECTIVE_CHARS", "").strip():
            values["max_objective_chars"] = raw
        if raw := env.get("GUARDIAN_BLOCKED_PATTERNS", "").strip():
            try:
                values["blocked_patterns"] = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError("GUARDIAN_BLOCKED_PATTERNS must be a JSON list") from exc
        if raw := env.get("GUARDIAN_DETECT_SECRETS", "").strip():
            values["detect_secrets"] = raw
        return cls.model_validate(values)


class GuardianAgent:
    name = "guardian"
    description = "Rule-based policy and security checks on objectives and agent outputs."

    def __init__(self, policy: GuardianPolicy | None = None):
        self.policy = policy or GuardianPolicy()
        self._blocked = [re.compile(p, re.IGNORECASE) for p in self.policy.blocked_patterns]

    def check_objective(self, objective: str) -> list[GuardianFinding]:
        findings: list[GuardianFinding] = []
        limit = self.policy.max_objective_chars
        if len(objective) > limit:
            findings.append(
                GuardianFinding(
                    rule="objective_too_long",
                    target="objective",
                    detail=f"objective has {len(objective)} characters, the limit is {limit}",
                )
            )
        findings.extend(self._blocked_findings(objective, "objective", None))
        return findings

    def check_output(self, text: str, *, task_id: str | None = None) -> list[GuardianFinding]:
        return self._check_data(text, "output", task_id)

    def check_tool_data(
        self,
        text: str,
        *,
        target: Literal["tool_arguments", "tool_result"],
        task_id: str | None = None,
    ) -> list[GuardianFinding]:
        """Check the arguments of a tool call, or a tool's result."""
        return self._check_data(text, target, task_id)

    def _check_data(self, text: str, target: _Target, task_id: str | None) -> list[GuardianFinding]:
        noun = _NOUNS[target]
        findings: list[GuardianFinding] = []
        if self.policy.detect_secrets:
            for label, pattern in SECRET_PATTERNS.items():
                if pattern.search(text):
                    findings.append(
                        GuardianFinding(
                            rule="secret_detected",
                            target=target,
                            detail=f"{noun} contains what looks like a {label}",
                            task_id=task_id,
                        )
                    )
        findings.extend(self._blocked_findings(text, target, task_id))
        return findings

    def _blocked_findings(
        self, text: str, target: _Target, task_id: str | None
    ) -> list[GuardianFinding]:
        return [
            GuardianFinding(
                rule="blocked_pattern",
                target=target,
                detail=f"{_NOUNS[target]} matches blocked pattern #{index + 1}",
                task_id=task_id,
            )
            for index, pattern in enumerate(self._blocked)
            if pattern.search(text)
        ]


def describe(findings: list[GuardianFinding]) -> str:
    return "; ".join(f.detail for f in findings)
