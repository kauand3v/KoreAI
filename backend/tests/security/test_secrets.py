"""Secrets from environment variables or files, and redaction from logs."""

import json
import logging
import sys

import pytest

from app.core.config import Settings
from app.core.llm import LLMSettings
from app.integrations.slack import SlackSettings
from app.knowledge import KnowledgeSettings
from app.security import secrets
from app.security.secrets import (
    REDACTED,
    RedactingFilter,
    SecretError,
    read_secret,
    redact,
)
from app.tools import RestConnector, RestConnectorConfig, ToolsConfig, ToolsConfigError

OPENAI_KEY = "sk-" + "a" * 40


@pytest.fixture(autouse=True)
def fresh_memory():
    secrets.forget_all()
    yield
    secrets.forget_all()


def secret_file(tmp_path, content: str, name: str = "secret"):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return str(path)


def test_read_from_the_environment():
    assert read_secret("TOKEN", {"TOKEN": " value-123 "}) == "value-123"


def test_read_from_a_file_with_the_trailing_newline_removed(tmp_path):
    path = secret_file(tmp_path, "from-a-file\n")
    assert read_secret("TOKEN", {"TOKEN_FILE": path}) == "from-a-file"


@pytest.mark.parametrize("env", [{}, {"TOKEN": "  "}, {"TOKEN": "", "TOKEN_FILE": ""}])
def test_unset_or_empty_is_none(env):
    assert read_secret("TOKEN", env) is None


def test_both_sources_is_an_error(tmp_path):
    path = secret_file(tmp_path, "x" * 10)
    with pytest.raises(SecretError, match="TOKEN or TOKEN_FILE, not both"):
        read_secret("TOKEN", {"TOKEN": "y" * 10, "TOKEN_FILE": path})


@pytest.mark.parametrize(
    ("content", "message"),
    [(None, "does not exist"), ("", "is empty"), ("x" * 70_000, "larger than a secret")],
)
def test_unusable_files_are_errors(tmp_path, content, message):
    path = str(tmp_path / "missing") if content is None else secret_file(tmp_path, content)
    with pytest.raises(SecretError, match=message):
        read_secret("TOKEN", {"TOKEN_FILE": path})


def test_secrets_read_are_redacted_and_short_values_are_not():
    read_secret("TOKEN", {"TOKEN": "correct-horse-battery"})
    read_secret("PIN", {"PIN": "1234"})
    assert redact("token=correct-horse-battery pin=1234") == f"token={REDACTED} pin=1234"


def test_credential_shapes_are_redacted_even_when_unknown():
    text = f"key {OPENAI_KEY} and kai_0123456789ab_{'B' * 43}"
    assert redact(text) == f"key {REDACTED} and {REDACTED}"


def test_the_log_filter_redacts_messages_arguments_and_tracebacks():
    read_secret("TOKEN", {"TOKEN": "super-secret-value"})
    try:
        raise RuntimeError("failed with super-secret-value")
    except RuntimeError:
        record = logging.LogRecord(
            "x", logging.ERROR, __file__, 1, "auth %s", ("super-secret-value",), sys.exc_info()
        )
    assert RedactingFilter().filter(record) is True
    assert record.getMessage() == f"auth {REDACTED}"
    assert "super-secret-value" not in record.exc_text and REDACTED in record.exc_text


def test_logging_is_configured_with_redaction():
    from app.core.logging import configure_logging

    configure_logging("INFO")
    root = logging.getLogger()
    assert any(isinstance(f, RedactingFilter) for h in root.handlers for f in h.filters)


def test_settings_read_runs_api_key_and_metrics_token_files(tmp_path, monkeypatch):
    monkeypatch.delenv("RUNS_API_KEY", raising=False)
    monkeypatch.setenv("RUNS_API_KEY_FILE", secret_file(tmp_path, "r" * 40 + "\n", "runs"))
    monkeypatch.setenv("METRICS_TOKEN_FILE", secret_file(tmp_path, "m" * 40, "metrics"))
    settings = Settings(_env_file=None, runs_api_enabled=True, metrics_enabled=True)
    assert settings.runs_api_key.get_secret_value() == "r" * 40
    assert settings.metrics_token.get_secret_value() == "m" * 40
    assert redact("r" * 40) == REDACTED


def test_an_empty_variable_does_not_hide_its_secret_file(tmp_path, monkeypatch):
    # Docker Compose passes unset variables as empty strings.
    monkeypatch.setenv("RUNS_API_KEY", "")
    monkeypatch.setenv("RUNS_API_KEY_FILE", secret_file(tmp_path, "r" * 40))
    settings = Settings(_env_file=None, runs_api_enabled=True)
    assert settings.runs_api_key.get_secret_value() == "r" * 40


def test_settings_refuse_a_secret_set_twice(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNS_API_KEY", "r" * 40)
    monkeypatch.setenv("RUNS_API_KEY_FILE", secret_file(tmp_path, "r" * 40))
    with pytest.raises(SecretError, match="not both"):
        Settings(_env_file=None)


def test_provider_qdrant_and_slack_secrets_can_come_from_files(tmp_path):
    env = {
        "OPENAI_API_KEY_FILE": secret_file(tmp_path, OPENAI_KEY, "openai"),
        "QDRANT_API_KEY_FILE": secret_file(tmp_path, "qdrant-secret", "qdrant"),
        "SLACK_BOT_TOKEN_FILE": secret_file(tmp_path, "xoxb-123-abc", "bot"),
        "SLACK_SIGNING_SECRET_FILE": secret_file(tmp_path, "signing-secret", "signing"),
    }
    assert LLMSettings.from_env(env).openai_api_key.get_secret_value() == OPENAI_KEY
    assert KnowledgeSettings.from_env(env).qdrant_api_key.get_secret_value() == "qdrant-secret"
    slack = SlackSettings.from_env(env)
    assert slack.bot_token.get_secret_value() == "xoxb-123-abc"
    assert slack.signing_secret.get_secret_value() == "signing-secret"


CONNECTOR = {
    "name": "crm",
    "base_url": "https://crm.example.com/api",
    "auth": {"type": "bearer", "secret_env": "CRM_API_TOKEN"},
    "operations": [{"name": "find", "description": "Find.", "method": "GET", "path": "/c"}],
}


def test_connector_credentials_can_come_from_a_file(tmp_path):
    config = RestConnectorConfig.model_validate(CONNECTOR)
    env = {"CRM_API_TOKEN_FILE": secret_file(tmp_path, "crm-token-value")}
    connector = RestConnector.from_env(config, env)
    assert connector._headers["Authorization"] == "Bearer crm-token-value"
    with pytest.raises(ValueError, match="CRM_API_TOKEN_FILE"):
        RestConnector.from_env(config, {})


def test_a_tools_file_with_a_credential_is_refused(tmp_path):
    leaked = {**CONNECTOR, "headers": {"X-Note": OPENAI_KEY}}
    path = tmp_path / "tools.json"
    path.write_text(json.dumps({"connectors": [leaked]}), encoding="utf-8")
    with pytest.raises(ToolsConfigError, match="looks like a OpenAI API key"):
        ToolsConfig.load(path)
    path.write_text(json.dumps({"connectors": [CONNECTOR]}), encoding="utf-8")
    assert ToolsConfig.load(path).connectors[0].name == "crm"
