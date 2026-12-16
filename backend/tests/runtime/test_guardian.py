import asyncio
import json

import pytest
from pydantic import ValidationError

from app.agents import AgentRegistry, AgentTask, GuardianAgent, GuardianPolicy
from app.orchestration import Orchestrator, Planner, RunStatus, TaskStatus

from .conftest import FakeAgent, ScriptedClient

SECRETS = {
    "private key": "-----BEGIN RSA PRIVATE KEY-----\nMIIE...",
    "AWS access key": "AKIAIOSFODNN7EXAMPLE",
    "GitHub token": "ghp_" + "a" * 36,
    "OpenAI API key": "sk-proj-" + "b" * 40,
    "Anthropic API key": "sk-ant-" + "c" * 40,
    "Slack token": "xoxb-1234567890-abcdef",
    "Google API key": "AIza" + "d" * 35,
}


def test_objective_length_limit():
    guardian = GuardianAgent(GuardianPolicy(max_objective_chars=10))

    assert guardian.check_objective("short") == []
    (finding,) = guardian.check_objective("x" * 11)
    assert finding.rule == "objective_too_long"
    assert "11 characters" in finding.detail


def test_blocked_patterns_are_case_insensitive_and_do_not_echo_text():
    guardian = GuardianAgent(GuardianPolicy(blocked_patterns=[r"drop\s+table", "cpf"]))

    findings = guardian.check_objective("please DROP  TABLE users")

    assert [f.rule for f in findings] == ["blocked_pattern"]
    assert findings[0].detail == "objective matches blocked pattern #1"
    assert guardian.check_output("cpf: 123", task_id="t")[0].task_id == "t"


@pytest.mark.parametrize(("label", "secret"), SECRETS.items())
def test_secrets_in_outputs_are_detected_without_being_copied(label, secret):
    (finding,) = GuardianAgent().check_output(f"here you go: {secret}")

    assert finding.rule == "secret_detected"
    assert label in finding.detail
    assert secret not in finding.model_dump_json()


def test_ordinary_text_passes():
    text = "Revenue grew 10% to $2.3M. Contact: ops@example.com. Ticket sk-123."
    assert GuardianAgent().check_output(text) == []


def test_secret_detection_can_be_turned_off():
    guardian = GuardianAgent(GuardianPolicy(detect_secrets=False))
    assert guardian.check_output(SECRETS["AWS access key"]) == []


def test_policy_from_env():
    policy = GuardianPolicy.from_env(
        {
            "GUARDIAN_MAX_OBJECTIVE_CHARS": "500",
            "GUARDIAN_BLOCKED_PATTERNS": json.dumps(["secret project", r"\bssn\b"]),
            "GUARDIAN_DETECT_SECRETS": "false",
        }
    )
    assert policy == GuardianPolicy(
        max_objective_chars=500,
        blocked_patterns=["secret project", r"\bssn\b"],
        detect_secrets=False,
    )
    assert GuardianPolicy.from_env({}) == GuardianPolicy()


@pytest.mark.parametrize(
    "env",
    [
        {"GUARDIAN_BLOCKED_PATTERNS": "not json"},
        {"GUARDIAN_BLOCKED_PATTERNS": '["(unclosed"]'},
        {"GUARDIAN_MAX_OBJECTIVE_CHARS": "0"},
    ],
)
def test_invalid_policy_is_rejected(env):
    with pytest.raises((ValueError, ValidationError)):
        GuardianPolicy.from_env(env)


def test_blocked_objective_never_reaches_a_model():
    planner_client = ScriptedClient()  # any call would fail the test
    analyst = FakeAgent("analyst")
    orch = Orchestrator(
        AgentRegistry([analyst]),
        Planner(planner_client),
        guardian=GuardianAgent(GuardianPolicy(blocked_patterns=["forbidden"])),
    )

    run = asyncio.run(orch.run("do the forbidden thing"))

    assert run.status is RunStatus.FAILED
    assert run.error == "blocked by guardian: objective matches blocked pattern #1"
    assert [f.rule for f in run.guardian_findings] == ["blocked_pattern"]
    assert planner_client.requests == [] and analyst.tasks == []
    assert orch.store.get(run.id) is run


def test_secret_in_task_output_is_dropped_and_not_passed_on():
    secret = SECRETS["GitHub token"]

    async def leak(task: AgentTask) -> str:
        return f"found it: {secret}"

    writer = FakeAgent("creative")
    plan = json.dumps(
        {
            "tasks": [
                {"id": "find", "agent": "analyst", "instruction": "find"},
                {"id": "write", "agent": "creative", "instruction": "w", "depends_on": ["find"]},
            ]
        }
    )
    orch = Orchestrator(
        AgentRegistry([FakeAgent("analyst", leak), writer]),
        Planner(ScriptedClient([plan])),
        guardian=GuardianAgent(),
    )

    run = asyncio.run(orch.run("o"))

    assert run.status is RunStatus.FAILED
    find = run.task("find")
    assert find.status is TaskStatus.FAILED
    assert find.output is None
    assert find.error == "blocked by guardian: output contains what looks like a GitHub token"
    assert find.usage.total_tokens == 3  # tokens still counted
    assert run.task("write").status is TaskStatus.SKIPPED
    assert writer.tasks == []
    assert run.guardian_findings[0].task_id == "find"
    assert secret not in run.model_dump_json()
