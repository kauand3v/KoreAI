import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_settings_defaults(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("LOG_LEVEL", raising=False)

    settings = Settings(_env_file=None)

    assert settings.environment == "development"
    assert settings.log_level == "INFO"


def test_settings_read_from_environment(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("LOG_LEVEL", "debug")

    settings = Settings(_env_file=None)

    assert settings.environment == "production"
    assert settings.log_level == "DEBUG"


def test_settings_reject_unknown_environment(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "staging")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_an_empty_per_tenant_run_limit_means_no_limit(monkeypatch):
    # Docker Compose passes unset variables as empty strings.
    monkeypatch.setenv("RUNS_MAX_ACTIVE_PER_TENANT", "")
    assert Settings(_env_file=None).runs_max_active_per_tenant is None

    monkeypatch.setenv("RUNS_MAX_ACTIVE_PER_TENANT", "3")
    assert Settings(_env_file=None).runs_max_active_per_tenant == 3

    monkeypatch.setenv("RUNS_MAX_ACTIVE_PER_TENANT", "0")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
