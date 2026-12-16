"""The production env template (infrastructure/compose/production.env.example)
starts the model layer as written, with only the OpenAI key file, and with the
other providers once their lines are uncommented and their key files exist."""

import asyncio
import re
from pathlib import Path

from app.core.llm import LLMSettings, build_router

EXAMPLE = (
    Path(__file__).resolve().parents[2] / "infrastructure" / "compose" / "production.env.example"
)
PROVIDER_LINES = re.compile(
    r"^# ((?:ANTHROPIC_API_KEY_FILE|GOOGLE_API_KEY_FILE|FALLBACK_MODEL)=.*)$"
)


def env_from_example(secrets: Path, *, uncomment_providers: bool = False) -> dict[str, str]:
    env = {}
    for line in EXAMPLE.read_text().splitlines():
        if uncomment_providers and (match := PROVIDER_LINES.match(line)):
            line = match.group(1)
        if not line.strip() or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        env[key] = value.replace("/run/secrets/", f"{secrets}/")
    return env


def chain(env: dict[str, str]) -> list[str]:
    router = build_router(LLMSettings.from_env(env))
    try:
        return [str(ref) for ref in router.chain()]
    finally:
        asyncio.run(router.registry.aclose())


def test_the_template_starts_with_only_the_openai_key(tmp_path):
    (tmp_path / "openai_api_key").write_text("sk-test")
    assert chain(env_from_example(tmp_path)) == ["openai/gpt-4o-mini"]


def test_the_other_providers_start_once_uncommented_with_their_keys(tmp_path):
    for name in ("openai_api_key", "anthropic_api_key", "google_api_key"):
        (tmp_path / name).write_text("key")
    env = env_from_example(tmp_path, uncomment_providers=True)
    assert chain(env) == [
        "openai/gpt-4o-mini",
        "anthropic/claude-sonnet-5-5",
        "google/gemini-3.8-flash",
    ]
