from decimal import Decimal

import pytest
from anthropic.types import Usage

from faredesk.pricing import estimate_cost


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("claude-haiku-5-5", Decimal("0.60")),
        ("claude-sonnet-5-5", Decimal("12.00")),
        ("claude-opus-5-5", Decimal("24.00")),
    ],
)
def test_one_million_tokens_each_way(model: str, expected: Decimal) -> None:
    usage = Usage(input_tokens=1_000_000, output_tokens=1_000_000)

    assert estimate_cost(model, usage) == expected


def test_small_request_keeps_full_precision() -> None:
    usage = Usage(input_tokens=12, output_tokens=34)

    assert estimate_cost("claude-haiku-5-5", usage) == Decimal("0.0000182")


def test_no_tokens_costs_nothing() -> None:
    assert estimate_cost("claude-opus-5-5", Usage(input_tokens=0, output_tokens=0)) == 0


def test_unknown_model_is_rejected() -> None:
    with pytest.raises(ValueError, match="No price for model 'unknown'"):
        estimate_cost("unknown", Usage(input_tokens=1, output_tokens=1))


def test_cache_tokens_are_priced_apart() -> None:
    usage = Usage(
        input_tokens=1_000_000,
        output_tokens=0,
        cache_creation_input_tokens=1_000_000,
        cache_read_input_tokens=1_000_000,
    )

    # Sonnet 5.5: 2.00 input + 2.50 cache write + 0.10 cache read.
    assert estimate_cost("claude-sonnet-5-5", usage) == Decimal("4.60")
