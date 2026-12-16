"""Provider-neutral data types for LLM calls.

Every adapter translates these types to and from its provider's wire format,
so the rest of the platform never depends on a specific vendor's API shape.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

Role = Literal["system", "user", "assistant"]


class Message(BaseModel):
    role: Role
    content: str


class ChatRequest(BaseModel):
    """A chat completion request, independent of the provider that serves it."""

    messages: list[Message] = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, gt=0)


class Usage(BaseModel):
    """Token counts reported by the provider (0 when it does not report them)."""

    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class ChatResponse(BaseModel):
    content: str
    provider: str
    model: str
    usage: Usage = Field(default_factory=Usage)
    finish_reason: str | None = None


class ModelRef(BaseModel):
    """A model identified as ``<provider>/<model>``, e.g. ``ollama/llama3.1``.

    Only the first ``/`` separates the provider, so model names that contain
    slashes (``openai/org/model``) are preserved.
    """

    provider: str
    model: str

    @field_validator("provider", "model")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value

    @classmethod
    def parse(cls, ref: str) -> ModelRef:
        provider, sep, model = ref.strip().partition("/")
        if not sep:
            raise ValueError(f"invalid model reference {ref!r}: expected '<provider>/<model>'")
        return cls(provider=provider.lower(), model=model)

    def __str__(self) -> str:
        return f"{self.provider}/{self.model}"
