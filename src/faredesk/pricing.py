from decimal import Decimal

from anthropic.types import Usage
from pydantic import BaseModel, ConfigDict

TOKENS_PER_PRICE_UNIT = Decimal(1_000_000)


class ModelPrice(BaseModel):
    """Price of one model, in USD per million tokens."""

    model_config = ConfigDict(frozen=True)

    input_usd: Decimal
    output_usd: Decimal


# claude-haiku-5-5 has these prices for prompts up to 100K tokens only; longer prompts cost more.
PRICES: dict[str, ModelPrice] = {
    "claude-haiku-5-5": ModelPrice(input_usd=Decimal("0.10"), output_usd=Decimal("0.50")),
    "claude-sonnet-5-5": ModelPrice(input_usd=Decimal("2.00"), output_usd=Decimal("10.00")),
    "claude-opus-5-5": ModelPrice(input_usd=Decimal("4.00"), output_usd=Decimal("20.00")),
}


def get_price(model: str) -> ModelPrice:
    """Return the price of a model, or raise ValueError if it is not in the table."""
    try:
        return PRICES[model]
    except KeyError:
        known = ", ".join(PRICES)
        raise ValueError(f"No price for model '{model}'. Known models: {known}.") from None


def estimate_cost(model: str, usage: Usage) -> Decimal:
    """Estimate the cost in USD of one request. Prompt cache tokens are not counted."""
    price = get_price(model)
    total = usage.input_tokens * price.input_usd + usage.output_tokens * price.output_usd
    return total / TOKENS_PER_PRICE_UNIT
