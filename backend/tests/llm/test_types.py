import pytest
from pydantic import ValidationError

from app.core.llm import ChatRequest, ModelRef, Usage


def test_model_ref_parses_provider_and_model():
    ref = ModelRef.parse("OpenAI/gpt-4o-mini")
    assert (ref.provider, ref.model) == ("openai", "gpt-4o-mini")
    assert str(ref) == "openai/gpt-4o-mini"


def test_model_ref_keeps_slashes_in_model_name():
    assert ModelRef.parse("openai/org/model").model == "org/model"


@pytest.mark.parametrize("bad", ["llama3", "/llama3", "ollama/", "  "])
def test_model_ref_rejects_invalid(bad):
    with pytest.raises(ValueError):
        ModelRef.parse(bad)


def test_chat_request_needs_a_message():
    with pytest.raises(ValidationError):
        ChatRequest(messages=[])


def test_usage_total():
    assert Usage(prompt_tokens=3, completion_tokens=4).total_tokens == 7
