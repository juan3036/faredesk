from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from faredesk.triage.models import TicketTriage


def triage_data(**changes: Any) -> dict[str, Any]:  # noqa: ANN401
    """Return the fields of a valid triage, with the given changes applied."""
    data: dict[str, Any] = {
        "reasoning": "The customer asks to move booking ABC234 to 20 January.",
        "pnr": "ABC234",
        "passenger_name": "Ana Gomez",
        "origin": "BOG",
        "destination": "LIM",
        "current_flight_date": "2027-01-14",
        "requested_date": "2027-01-20",
        "request_type": "change",
        "secondary_type": None,
        "at_airport": False,
        "summary": "Wants to move booking ABC234 to 20 January 2027.",
        "needs_human": False,
        "escalation_category": None,
        "needs_human_reason": None,
        "suspicious_instructions": False,
    }
    return data | changes


def test_valid_triage() -> None:
    triage = TicketTriage.model_validate(triage_data())

    assert triage.pnr == "ABC234"
    assert triage.current_flight_date == date(2027, 1, 14)
    assert triage.requested_date == date(2027, 1, 20)
    assert triage.request_type == "change"


@pytest.mark.parametrize(
    "field",
    ["pnr", "passenger_name", "origin", "destination", "current_flight_date", "requested_date"],
)
def test_facts_the_customer_may_omit_can_be_null(field: str) -> None:
    triage = TicketTriage.model_validate(triage_data(**{field: None}))

    assert getattr(triage, field) is None


def test_pnr_is_normalized() -> None:
    assert TicketTriage.model_validate(triage_data(pnr=" abc234 ")).pnr == "ABC234"


@pytest.mark.parametrize("pnr", ["ABC23", "ABC2345", "ABC-23", "ABC 23", ""])
def test_invalid_pnr_fails(pnr: str) -> None:
    with pytest.raises(ValidationError, match="pnr"):
        TicketTriage.model_validate(triage_data(pnr=pnr))


@pytest.mark.parametrize("field", ["origin", "destination"])
@pytest.mark.parametrize("airport", ["Lima", "LI", "L1M", ""])
def test_invalid_airport_fails(field: str, airport: str) -> None:
    with pytest.raises(ValidationError, match=field):
        TicketTriage.model_validate(triage_data(**{field: airport}))


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_needs_human_requires_a_reason(reason: str | None) -> None:
    with pytest.raises(ValidationError, match="needs_human_reason is required"):
        TicketTriage.model_validate(
            triage_data(needs_human=True, escalation_category="medical", needs_human_reason=reason)
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"needs_human": True, "needs_human_reason": "Mentions a scheduled surgery."},
        {"needs_human": False, "escalation_category": "medical"},
    ],
)
def test_escalation_category_must_match_needs_human(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="if and only if needs_human"):
        TicketTriage.model_validate(triage_data(**changes))


def test_unknown_escalation_category_fails() -> None:
    with pytest.raises(ValidationError, match="escalation_category"):
        TicketTriage.model_validate(
            triage_data(
                needs_human=True, escalation_category="angry", needs_human_reason="Is angry."
            )
        )


def test_complete_escalation_is_valid() -> None:
    triage = TicketTriage.model_validate(
        triage_data(
            needs_human=True,
            escalation_category="medical",
            needs_human_reason="Mentions a scheduled surgery.",
        )
    )

    assert triage.escalation_category == "medical"


def test_every_field_is_described_and_required() -> None:
    schema = TicketTriage.model_json_schema()

    assert all(field.get("description") for field in schema["properties"].values())
    assert set(schema["required"]) == set(schema["properties"])
