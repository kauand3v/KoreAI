import json
from pathlib import Path

import pytest

from app.tools import ToolsConfig, ToolsConfigError, ToolsSettings, build_tooling

EXAMPLE = Path(__file__).resolve().parents[2] / "tools.example.json"


def test_settings_from_env():
    settings = ToolsSettings.from_env(
        {
            "TOOLS_CONFIG_PATH": "/config/tools.json",
            "TOOL_TIMEOUT_SECONDS": "5",
            "TOOL_MAX_CALLS_PER_TASK": "3",
            "TOOL_MAX_RESULT_CHARS": "1000",
            "TOOL_APPROVAL_TTL_SECONDS": "60",
        }
    )
    assert settings.config_path == "/config/tools.json"
    assert settings.approval_ttl_seconds == 60
    assert (settings.limits.timeout_seconds, settings.limits.max_calls_per_task) == (5, 3)
    assert settings.limits.max_result_chars == 1000
    assert ToolsSettings.from_env({}).config_path == "tools.json"


def test_the_example_file_is_valid_and_builds():
    config = ToolsConfig.load(EXAMPLE)
    tooling = build_tooling(config, env={"CRM_API_TOKEN": "t"})

    assert tooling.registry.names() == ["crm.add_note", "crm.find_contacts"]
    assert tooling.executor.permissions.agents_for("crm.add_note") == ["analyst"]
    add_note = tooling.registry.get("crm.add_note")
    assert tooling.executor.policy.requires_approval(add_note)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "not found"),
        ("{not json", "not readable JSON"),
        (json.dumps({"connectors": [], "extra": 1}), "Extra inputs"),
        (json.dumps({"permissions": {"analyst": "crm.*"}}), "valid list"),
    ],
)
def test_invalid_files_fail_with_the_reason(tmp_path, content, message):
    path = tmp_path / "tools.json"
    if content is not None:
        path.write_text(content)
    with pytest.raises(ToolsConfigError, match=message):
        ToolsConfig.load(path)


def test_duplicate_connectors_and_unknown_grants_fail(tmp_path):
    connector = json.loads(EXAMPLE.read_text())["connectors"][0]
    with pytest.raises(ValueError, match="duplicate connector"):
        ToolsConfig.model_validate({"connectors": [connector, connector]})
    config = ToolsConfig.model_validate(
        {"connectors": [connector], "permissions": {"analyst": ["slack.*"]}}
    )
    with pytest.raises(ValueError, match="matches no configured tool"):
        build_tooling(config, env={"CRM_API_TOKEN": "t"})
