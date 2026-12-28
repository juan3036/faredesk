"""Cases of docs/test-cases-change-refund.md, one pytest.param per row of the table."""

from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest

from booking_data import booking_data
from faredesk.booking import Booking
from faredesk.policy.penalty import (
    Decision,
    PenaltyRequest,
    RequestType,
    RuleId,
    calculate_penalty,
)
from faredesk.reference import REFERENCE_NOW


def at(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    """A time in the time zone of REFERENCE_NOW: the table uses a single time zone."""
    return datetime(year, month, day, hour, minute, tzinfo=REFERENCE_NOW.tzinfo)


DEFAULT_BOOKED_AT = at(2026, 11, 1, 10)

# fare family -> (ticket_price, taxes_amount), from the shared assumptions of the table.
FARE_AMOUNTS: dict[str, tuple[str, str]] = {
    "Basic": ("120.00", "30.00"),
    "Classic": ("200.00", "40.00"),
    "Flex": ("300.00", "50.00"),
}


def make_booking(fare: str, departure_at: datetime, **changes: Any) -> Booking:  # noqa: ANN401
    """A confirmed booking with the table's amounts, bought on DEFAULT_BOOKED_AT by default."""
    ticket_price, taxes_amount = FARE_AMOUNTS[fare]
    fields = {
        "fare_family": fare,
        "ticket_price": ticket_price,
        "taxes_amount": taxes_amount,
        "departure_at": departure_at,
        "booked_at": DEFAULT_BOOKED_AT,
    }
    return Booking.model_validate(booking_data(**(fields | changes)))


REFUND = PenaltyRequest(request_type=RequestType.REFUND)


def change(new_price: str) -> PenaltyRequest:
    return PenaltyRequest(request_type=RequestType.CHANGE, new_price=Decimal(new_price))


# None stands for "—" in the table: escalated, no amount calculated or promised.
CASES = [
    pytest.param(
        make_booking("Classic", at(2027, 1, 10, 12)),
        REFUND,
        Decision.APPROVE, RuleId.R07, "120.00", "0.00",
        id="01-classic-refund-normal",
    ),
    pytest.param(
        make_booking("Classic", at(2026, 12, 22, 12)),
        REFUND,
        Decision.APPROVE, RuleId.R07, "120.00", "0.00",
        id="02-classic-refund-exactly-168h",
    ),
    pytest.param(
        make_booking("Classic", at(2026, 12, 22, 11, 59)),
        REFUND,
        Decision.APPROVE, RuleId.R08, "40.00", "0.00",
        id="03-classic-refund-167h59m",
    ),
    pytest.param(
        make_booking("Flex", at(2026, 12, 16, 12)),
        REFUND,
        Decision.APPROVE, RuleId.R09, "300.00", "0.00",
        id="04-flex-refund-exactly-24h",
    ),
    pytest.param(
        make_booking("Flex", at(2026, 12, 16, 11, 59)),
        REFUND,
        Decision.APPROVE, RuleId.R10, "175.00", "0.00",
        id="05-flex-refund-23h59m",
    ),
    pytest.param(
        make_booking("Flex", at(2026, 12, 14, 12), travel_outcome="no_show"),
        REFUND,
        Decision.APPROVE, RuleId.R23, "50.00", "0.00",
        id="06-flex-no-show-refund",
    ),
    pytest.param(
        make_booking("Basic", at(2027, 1, 10, 12), booked_at=at(2026, 12, 14, 13)),
        REFUND,
        Decision.APPROVE, RuleId.R01, "120.00", "0.00",
        id="07-basic-grace-window-23h",
    ),
    pytest.param(
        make_booking("Basic", at(2027, 1, 10, 12), booked_at=at(2026, 12, 14, 12)),
        REFUND,
        Decision.APPROVE, RuleId.R01, "120.00", "0.00",
        id="08-basic-grace-window-exactly-24h",
    ),
    pytest.param(
        make_booking("Basic", at(2027, 1, 10, 12), booked_at=at(2026, 12, 14, 11, 59)),
        REFUND,
        Decision.APPROVE, RuleId.R06, "30.00", "0.00",
        id="09-basic-grace-window-expired-by-1m",
    ),
    pytest.param(
        make_booking("Basic", at(2026, 12, 18, 7), booked_at=at(2026, 12, 15, 7)),
        change("120.00"),
        Decision.DENY, RuleId.R03, "0.00", "0.00",
        id="10-basic-change-bought-72h-before",
    ),
    pytest.param(
        make_booking("Basic", at(2026, 12, 22, 8), booked_at=at(2026, 12, 15, 8)),
        change("150.00"),
        Decision.APPROVE, RuleId.R02, "0.00", "30.00",
        id="11-basic-change-bought-exactly-168h-before",
    ),
    pytest.param(
        make_booking("Classic", at(2027, 1, 10, 12)),
        change("250.00"),
        Decision.APPROVE, RuleId.R04, "0.00", "125.00",
        id="12-classic-change-fee-plus-difference",
    ),
    pytest.param(
        make_booking("Flex", at(2027, 1, 10, 12)),
        change("280.00"),
        Decision.APPROVE, RuleId.R05, "0.00", "0.00",
        id="13-flex-change-cheaper-flight",
    ),
    pytest.param(
        make_booking(
            "Basic", at(2026, 12, 16, 6), status="cancelled", cancelled_by="airline"
        ),
        REFUND,
        Decision.APPROVE, RuleId.R11, "120.00", "0.00",
        id="14-basic-airline-cancellation-refund",
    ),
    pytest.param(
        make_booking("Flex", at(2027, 1, 10, 12)),
        PenaltyRequest(request_type=RequestType.REFUND, medical_reason=True),
        Decision.ESCALATE, RuleId.E03, None, None,
        id="15-flex-medical-reason",
    ),
]  # fmt: skip


@pytest.mark.parametrize(("booking", "request_", "decision", "rule_id", "refund", "charge"), CASES)
def test_calculate_penalty(
    booking: Booking,
    request_: PenaltyRequest,
    decision: Decision,
    rule_id: RuleId,
    refund: str | None,
    charge: str | None,
) -> None:
    result = calculate_penalty(booking, request_, REFERENCE_NOW)

    assert result.decision == decision
    assert result.rule_id == rule_id
    assert result.refund_amount == (None if refund is None else Decimal(refund))
    assert result.change_fee == (None if charge is None else Decimal(charge))
    assert result.currency == "USD"
    assert result.explanation
    # Every R rule cites a formal section; the E rules come from internal policy, which has none.
    assert bool(result.rule_refs) == rule_id.startswith("R")


def test_reference_now_is_the_now_of_the_table() -> None:
    assert at(2026, 12, 15, 12) == REFERENCE_NOW
