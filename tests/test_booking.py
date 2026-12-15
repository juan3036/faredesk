from datetime import datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from booking_data import FUTURE, PAST, booking_data
from faredesk.booking import Booking
from faredesk.reference import REFERENCE_NOW


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"taxes_amount": "0.00"},
        {"taxes_amount": "300.00"},
        {"status": "changed"},  # Voluntary change: the airline did not move the flight.
        {"status": "changed", "airline_original_departure_at": FUTURE - timedelta(hours=4)},
        {"status": "cancelled", "cancelled_by": "airline"},
        {"status": "cancelled", "cancelled_by": "passenger", "departure_at": PAST},
        {"departure_at": PAST, "travel_outcome": "flown"},
        {"departure_at": PAST, "travel_outcome": "no_show"},
        {"departure_at": REFERENCE_NOW},
        {"booked_at": REFERENCE_NOW},
    ],
)
def test_valid_booking(changes: dict[str, Any]) -> None:
    Booking.model_validate(booking_data(**changes))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"pnr": "ABC23"}, "at least 6"),
        ({"pnr": "ABC2345"}, "at most 6"),
        ({"fare_family": "Premium"}, "fare_family"),
        ({"origin": "bog"}, "origin"),
        ({"destination": "LIMA"}, "destination"),
        ({"status": "pending"}, "status"),
        ({"ticket_price": "300.001"}, "decimal places"),
        ({"departure_at": datetime(2027, 1, 1, 10, 0)}, "timezone"),
        ({"taxes_amount": "-0.01"}, "between 0 and ticket_price"),
        ({"taxes_amount": "300.01"}, "between 0 and ticket_price"),
        ({"status": "cancelled"}, "if and only if"),
        ({"cancelled_by": "passenger"}, "if and only if"),
        ({"status": "cancelled", "cancelled_by": "agent"}, "cancelled_by"),
        ({"airline_original_departure_at": FUTURE}, "requires status 'changed'"),
        ({"departure_at": PAST, "travel_outcome": "lost"}, "travel_outcome"),
        ({"travel_outcome": "flown"}, "before REFERENCE_NOW"),
        ({"departure_at": REFERENCE_NOW, "travel_outcome": "flown"}, "before REFERENCE_NOW"),
        ({"departure_at": PAST}, "needs a travel_outcome"),
        (
            {
                "departure_at": PAST,
                "status": "cancelled",
                "cancelled_by": "passenger",
                "travel_outcome": "no_show",
            },
            "cancelled booking cannot have",
        ),
        ({"departure_at": PAST, "booked_at": REFERENCE_NOW, "travel_outcome": "flown"}, "after"),
        ({"booked_at": REFERENCE_NOW + timedelta(minutes=1)}, "after REFERENCE_NOW"),
        ({"seat": "12A"}, "Extra inputs"),
    ],
)
def test_invalid_booking(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Booking.model_validate(booking_data(**changes))
