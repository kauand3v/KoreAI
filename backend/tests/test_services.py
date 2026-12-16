"""Wiring of the default services from environment variables (no network)."""

import asyncio
import json
from pathlib import Path

import pytest

from app.agents import KnowledgeAgent
from app.core.config import Settings
from app.knowledge import QdrantVectorStore
from app.main import default_services
from app.memory import SQLiteRunStore
from app.security import SQLiteAuditStore

KEY = "k" * 40


def settings(tmp_path, **flags) -> Settings:
    return Settings(
        _env_file=None,
        runs_api_enabled=True,
        runs_api_key=KEY,
        sqlite_path=str(tmp_path / "data" / "koreai.db"),
        **flags,
    )


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in (
        "DEFAULT_MODEL",
        "FALLBACK_MODEL",
        "OPENAI_API_KEY",
        "EMBEDDING_MODEL",
        "BROWSER_ALLOWED_DOMAINS",
        "QDRANT_URL",
        "QDRANT_COLLECTION",
        "TOOLS_CONFIG_PATH",
        "CRM_API_TOKEN",
        "SLACK_BOT_TOKEN",
        "SLACK_SIGNING_SECRET",
        "SLACK_ALLOWED_CHANNELS",
        "SLACK_EVENTS_ENABLED",
        "SLACK_TENANT_ID",
        "SLACK_APPROVALS_CHANNEL",
        "SLACK_APPROVER_IDS",
        "SANDBOX_ENABLED",
        "SANDBOX_RUNTIME",
        "SANDBOX_IMAGE",
        "RUN_TIMEOUT_SECONDS",
        "RUN_MAX_TOKENS",
        "TRACE_MAX_SPANS",
        "TENANT_PERMISSIONS_PATH",
        "LLM_PRICES",
        "LLM_PRICE_CURRENCY",
    ):
        monkeypatch.delenv(key, raising=False)


def test_phase_2_services_by_default(tmp_path):
    services = default_services(settings(tmp_path))

    assert services.knowledge is None and services.conversations is None
    assert not isinstance(services.orchestrator.agents.get("researcher"), KnowledgeAgent)
    assert not isinstance(services.orchestrator.store, SQLiteRunStore)
    # Phase 5: the runs API always has its database, for API keys and the audit log.
    assert (tmp_path / "data" / "koreai.db").exists()
    assert isinstance(services.audit.store, SQLiteAuditStore)
    assert services.orchestrator.audit is services.audit
    assert services.api_keys is not None
    asyncio.run(services.close())


def test_memory_and_knowledge_are_wired_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("QDRANT_URL", "http://qdrant.internal:6333")
    monkeypatch.setenv("QDRANT_COLLECTION", "docs")
    services = default_services(settings(tmp_path, memory_enabled=True, knowledge_enabled=True))

    orchestrator = services.orchestrator
    assert isinstance(orchestrator.agents.get("researcher"), KnowledgeAgent)
    assert isinstance(orchestrator.store, SQLiteRunStore)
    assert orchestrator.memory is services.conversations
    assert isinstance(services.knowledge.store, QdrantVectorStore)
    assert services.knowledge.store.collection == "docs"
    assert services.knowledge.embedder.model_ref == "ollama/nomic-embed-text"
    assert (tmp_path / "data" / "koreai.db").exists()
    asyncio.run(services.close())


def test_an_embedding_model_without_its_provider_fails_at_startup(tmp_path, monkeypatch):
    from app.core.llm import ConfigurationError

    monkeypatch.setenv("EMBEDDING_MODEL", "openai/text-embedding-3-small")
    with pytest.raises(ConfigurationError, match="openai"):
        default_services(settings(tmp_path, knowledge_enabled=True))


EXAMPLE_TOOLS = Path(__file__).resolve().parents[1] / "tools.example.json"
SLACK_ENV = {
    "SLACK_BOT_TOKEN": "xoxb-1234-5678-abcdefghijkl",
    "SLACK_SIGNING_SECRET": "s" * 32,
    "SLACK_ALLOWED_CHANNELS": "C0SALES:sales",
    "SLACK_EVENTS_ENABLED": "true",
    "SLACK_APPROVALS_CHANNEL": "C0APPROVE",
    "SLACK_APPROVER_IDS": "U0ALICE",
}


def test_tools_and_slack_are_wired_from_env(tmp_path, monkeypatch):
    from app.integrations.slack import SlackEventHandler, SlackInteractionHandler
    from app.tools import SQLiteApprovalStore

    config = json.loads(EXAMPLE_TOOLS.read_text())
    config["permissions"]["creative"] = ["slack.post_message"]
    path = tmp_path / "tools.json"
    path.write_text(json.dumps(config))
    monkeypatch.setenv("TOOLS_CONFIG_PATH", str(path))
    monkeypatch.setenv("CRM_API_TOKEN", "crm-token")
    for key, value in SLACK_ENV.items():
        monkeypatch.setenv(key, value)

    services = default_services(settings(tmp_path, tools_enabled=True))

    tooling = services.tooling
    assert tooling.registry.names() == [
        "crm.add_note",
        "crm.find_contacts",
        "sandbox.run_python",  # Phase 5: SANDBOX_ENABLED defaults to true
        "slack.post_message",
        "slack.read_messages",
    ]
    assert isinstance(tooling.approvals.store, SQLiteApprovalStore)
    agents = services.orchestrator.agents
    assert [t.name for t in agents.get("creative").toolbox.tools] == ["slack.post_message"]
    assert agents.get("developer").toolbox is None
    assert tooling.executor.guard is services.orchestrator.guardian
    assert isinstance(services.slack.events, SlackEventHandler)
    assert isinstance(services.slack.interactions, SlackInteractionHandler)
    assert (tmp_path / "data" / "koreai.db").exists()
    asyncio.run(services.close())


def test_tools_without_a_config_file_fail_at_startup(tmp_path, monkeypatch):
    from app.tools import ToolsConfigError

    monkeypatch.setenv("TOOLS_CONFIG_PATH", str(tmp_path / "missing.json"))
    with pytest.raises(ToolsConfigError, match="not found"):
        default_services(settings(tmp_path, tools_enabled=True))


def test_a_missing_connector_secret_fails_at_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("TOOLS_CONFIG_PATH", str(EXAMPLE_TOOLS))
    with pytest.raises(ValueError, match="CRM_API_TOKEN"):
        default_services(settings(tmp_path, tools_enabled=True))


def test_slack_approvals_need_tools(tmp_path, monkeypatch):
    for key, value in SLACK_ENV.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match="SLACK_APPROVALS_CHANNEL requires TOOLS_ENABLED"):
        default_services(settings(tmp_path))


def test_slack_events_alone(tmp_path, monkeypatch):
    for key, value in SLACK_ENV.items():
        if key not in ("SLACK_APPROVALS_CHANNEL", "SLACK_APPROVER_IDS"):
            monkeypatch.setenv(key, value)

    services = default_services(settings(tmp_path))

    assert services.tooling is None
    assert services.slack.events is not None and services.slack.interactions is None
    assert services.orchestrator.agents.get("analyst").toolbox is None
    asyncio.run(services.close())


def test_with_api_keys_slack_needs_its_tenant(tmp_path, monkeypatch):
    for key, value in SLACK_ENV.items():
        if key not in ("SLACK_APPROVALS_CHANNEL", "SLACK_APPROVER_IDS"):
            monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match="need SLACK_TENANT_ID"):
        default_services(settings(tmp_path, auth_mode="api_keys"))

    monkeypatch.setenv("SLACK_TENANT_ID", "acme")
    services = default_services(settings(tmp_path, auth_mode="api_keys"))
    assert services.slack.events is not None and services.api_keys is not None
    asyncio.run(services.close())


def test_the_sandbox_tool_can_be_turned_off(tmp_path, monkeypatch):
    monkeypatch.setenv("SANDBOX_ENABLED", "false")
    monkeypatch.setenv("TOOLS_CONFIG_PATH", str(EXAMPLE_TOOLS))
    monkeypatch.setenv("CRM_API_TOKEN", "crm-token")

    services = default_services(settings(tmp_path, tools_enabled=True))

    assert "sandbox.run_python" not in services.tooling.registry.names()
    asyncio.run(services.close())


def test_tenant_permissions_are_wired_and_checked(tmp_path, monkeypatch):
    monkeypatch.setenv("TOOLS_CONFIG_PATH", str(EXAMPLE_TOOLS))
    monkeypatch.setenv("CRM_API_TOKEN", "crm-token")
    monkeypatch.setenv("SANDBOX_ENABLED", "false")
    path = tmp_path / "tenants.json"
    path.write_text(json.dumps({"tenants": {"acme": {"agents": ["analyst"], "tools": ["crm.*"]}}}))
    monkeypatch.setenv("TENANT_PERMISSIONS_PATH", str(path))

    services = default_services(settings(tmp_path, tools_enabled=True))
    assert services.orchestrator.agents_for("acme") == ["analyst"]
    assert services.tooling.executor.tenant_permissions is services.orchestrator.tenant_permissions
    asyncio.run(services.close())

    path.write_text(json.dumps({"tenants": {"acme": {"agents": ["accountant"]}}}))
    with pytest.raises(ValueError, match="unknown agent 'accountant'"):
        default_services(settings(tmp_path, tools_enabled=True))


def test_usage_is_metered_with_the_configured_prices(tmp_path, monkeypatch):
    from app.observability.usage import SQLiteUsageStore

    monkeypatch.setenv("LLM_PRICES", '{"ollama/*": {"input": 0}}')
    services = default_services(settings(tmp_path))
    assert isinstance(services.usage.store, SQLiteUsageStore)
    assert services.orchestrator.usage_meter is services.usage
    assert services.usage.prices.price_for("ollama", "llama3.1") is not None
    asyncio.run(services.close())

    monkeypatch.setenv("LLM_PRICES", "not json")
    with pytest.raises(ValueError, match="LLM_PRICES"):
        default_services(settings(tmp_path))


def test_the_example_tenants_file_fits_the_example_tools_file(tmp_path, monkeypatch):
    example = Path(__file__).resolve().parents[1] / "tenants.example.json"
    monkeypatch.setenv("TOOLS_CONFIG_PATH", str(EXAMPLE_TOOLS))
    monkeypatch.setenv("CRM_API_TOKEN", "crm-token")
    monkeypatch.setenv("SANDBOX_ENABLED", "false")
    monkeypatch.setenv("TENANT_PERMISSIONS_PATH", str(example))

    services = default_services(settings(tmp_path, tools_enabled=True))

    assert services.orchestrator.agents_for("globex") == ["researcher"]
    executor = services.tooling.executor
    add_note = services.tooling.registry.get("crm.add_note")
    assert executor.serves(add_note, "acme") and not executor.serves(add_note, "globex")
    assert not executor.serves(add_note, "initech")  # default: no tools
    asyncio.run(services.close())
