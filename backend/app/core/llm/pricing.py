"""Model prices, to turn token counts into cost.

Prices change and differ per contract, so none are built in: the operator
sets them in ``LLM_PRICES``, a JSON object from ``<provider>/<model>`` (or
``<provider>/*`` for every model of a provider) to prices per million
tokens::

    LLM_PRICES='{"openai/gpt-4o-mini": {"input": 0.15, "output": 0.60},
                 "ollama/*": {"input": 0, "output": 0}}'

``input`` prices prompt tokens (and embedding tokens), ``output`` prices
completion tokens. ``LLM_PRICE_CURRENCY`` (default ``USD``) only labels the
amounts. A model without a price has no cost: its tokens are still counted,
and reports say how many calls were not priced.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field, ValidationError

_KEY = re.compile(r"^[a-z0-9_-]+/(\*|[^\s]+)$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")


class ModelPrice(BaseModel):
    """Price per million tokens."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    input: float = Field(ge=0)
    output: float = Field(default=0.0, ge=0)


class PriceTable:
    def __init__(self, prices: Mapping[str, ModelPrice] | None = None, *, currency: str = "USD"):
        if not _CURRENCY.fullmatch(currency):
            raise ValueError("LLM_PRICE_CURRENCY must be a three-letter code such as USD")
        for key in prices or {}:
            if not _KEY.fullmatch(key):
                raise ValueError(
                    f"LLM_PRICES key {key!r} must be '<provider>/<model>' or '<provider>/*'"
                )
        self.prices = dict(prices or {})
        self.currency = currency

    def price_for(self, provider: str, model: str) -> ModelPrice | None:
        return self.prices.get(f"{provider}/{model}") or self.prices.get(f"{provider}/*")

    def cost(
        self, provider: str, model: str, prompt_tokens: int, completion_tokens: int = 0
    ) -> float | None:
        """Cost of one call, or ``None`` when the model has no price."""
        price = self.price_for(provider, model)
        if price is None:
            return None
        return (prompt_tokens * price.input + completion_tokens * price.output) / 1_000_000

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PriceTable:
        env = os.environ if env is None else env
        currency = env.get("LLM_PRICE_CURRENCY", "").strip() or "USD"
        raw = env.get("LLM_PRICES", "").strip()
        if not raw:
            return cls(currency=currency)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"LLM_PRICES is not valid JSON: {exc}") from None
        if not isinstance(data, dict):
            raise ValueError("LLM_PRICES must be a JSON object")
        try:
            prices = {key: ModelPrice.model_validate(value) for key, value in data.items()}
        except ValidationError as exc:
            raise ValueError(f"LLM_PRICES is invalid: {exc}") from None
        return cls(prices, currency=currency)
