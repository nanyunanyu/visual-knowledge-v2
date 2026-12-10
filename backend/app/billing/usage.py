"""Normalize provider usage payloads and calculate immutable call costs."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class UsageTokens:
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int


def _token_count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def normalize_usage(usage: Any) -> UsageTokens | None:
    if not isinstance(usage, dict):
        return None
    input_tokens = _token_count(usage.get("input_tokens"))
    if input_tokens is None:
        input_tokens = _token_count(usage.get("prompt_tokens"))
    output_tokens = _token_count(usage.get("output_tokens"))
    if output_tokens is None:
        output_tokens = _token_count(usage.get("completion_tokens"))
    if input_tokens is None or output_tokens is None:
        return None

    # Anthropic reports cache reads separately from input_tokens. OpenAI-compatible
    # APIs report cached tokens as a subset of prompt/input tokens.
    anthropic_cached = _token_count(usage.get("cache_read_input_tokens"))
    if anthropic_cached is not None:
        cached = anthropic_cached
        input_tokens += cached
    else:
        details = usage.get("input_tokens_details")
        if not isinstance(details, dict):
            details = usage.get("prompt_tokens_details")
        cached = _token_count(details.get("cached_tokens")) if isinstance(details, dict) else None
        if cached is None:
            cached = _token_count(usage.get("cached_tokens"))
        cached = min(cached or 0, input_tokens)

    return UsageTokens(input_tokens, output_tokens, cached)


def calculate_cost(tokens: UsageTokens, *, input_price: Decimal, output_price: Decimal,
                   cache_read_price: Decimal | None) -> Decimal:
    cached_price = cache_read_price if cache_read_price is not None else input_price
    regular_input = tokens.input_tokens - tokens.cache_read_tokens
    return (Decimal(regular_input) * input_price
            + Decimal(tokens.cache_read_tokens) * cached_price
            + Decimal(tokens.output_tokens) * output_price) / Decimal(1_000_000)
