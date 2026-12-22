from decimal import Decimal

from anthropic.types import Usage
from pydantic import BaseModel, ConfigDict

TOKENS_PER_PRICE_UNIT = Decimal(1_000_000)


class ModelPrice(BaseModel):
    """Price of one model, in USD per million tokens."""

    model_config = ConfigDict(frozen=True)

    input_usd: Decimal
    output_usd: Decimal
    # Prompt caching: a write with the default 5-minute TTL and a read of a cached prefix.
    cache_write_usd: Decimal
    cache_read_usd: Decimal


# claude-haiku-5-5 has these prices for prompts up to 100K tokens only; longer prompts cost more.
# Cache writes are 1.25x the input price. Cache reads are 0.05x on Sonnet 5.5 and Opus 5.5;
# for Haiku 5.5 the usual 0.1x is assumed.
PRICES: dict[str, ModelPrice] = {
    "claude-haiku-5-5": ModelPrice(
        input_usd=Decimal("0.10"),
        output_usd=Decimal("0.50"),
        cache_write_usd=Decimal("0.125"),
        cache_read_usd=Decimal("0.01"),
    ),
    "claude-sonnet-5-5": ModelPrice(
        input_usd=Decimal("2.00"),
        output_usd=Decimal("10.00"),
        cache_write_usd=Decimal("2.50"),
        cache_read_usd=Decimal("0.10"),
    ),
    "claude-opus-5-5": ModelPrice(
        input_usd=Decimal("4.00"),
        output_usd=Decimal("20.00"),
        cache_write_usd=Decimal("5.00"),
        cache_read_usd=Decimal("0.20"),
    ),
}


def get_price(model: str) -> ModelPrice:
    """Return the price of a model, or raise ValueError if it is not in the table."""
    try:
        return PRICES[model]
    except KeyError:
        known = ", ".join(PRICES)
        raise ValueError(f"No price for model '{model}'. Known models: {known}.") from None


def estimate_cost(model: str, usage: Usage) -> Decimal:
    """Estimate the cost in USD of one request, prompt cache writes and reads included.

    usage.input_tokens counts only the uncached input; cached tokens are reported apart.
    """
    price = get_price(model)
    cache_write = usage.cache_creation_input_tokens or 0
    cache_read = usage.cache_read_input_tokens or 0
    total = (
        usage.input_tokens * price.input_usd
        + usage.output_tokens * price.output_usd
        + cache_write * price.cache_write_usd
        + cache_read * price.cache_read_usd
    )
    return total / TOKENS_PER_PRICE_UNIT
