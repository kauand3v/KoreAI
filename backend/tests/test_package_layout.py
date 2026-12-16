"""Guards the target package layout from KoreAI.txt (Project Structure)."""

import importlib

import pytest

TARGET_PACKAGES = [
    "app.api",
    "app.core",
    "app.agents",
    "app.orchestration",
    "app.knowledge",
    "app.memory",
    "app.tools",
    "app.integrations",
    "app.security",
    "app.observability",
]


@pytest.mark.parametrize("name", TARGET_PACKAGES)
def test_target_package_is_importable_and_documented(name):
    module = importlib.import_module(name)

    assert module.__doc__, f"{name} must document its purpose and roadmap phase"
