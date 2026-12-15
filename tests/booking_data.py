"""Valid booking data shared by the tests."""

from datetime import timedelta
from typing import Any

from faredesk.reference import REFERENCE_NOW

FUTURE = REFERENCE_NOW + timedelta(days=10)
PAST = REFERENCE_NOW - timedelta(days=2)


def booking_data(**changes: Any) -> dict[str, Any]:  # noqa: ANN401  # any field, any type
    """Return the fields of a valid booking, with the given ones replaced."""
    data: dict[str, Any] = {
        "pnr": "ABC234",
        "passenger_name": "Ana Rojas",
        "email": "ana.rojas@example.com",
        "fare_family": "Classic",
        "origin": "BOG",
        "destination": "LIM",
        "departure_at": FUTURE,
        "ticket_price": "300.00",
        "currency": "USD",
        "status": "confirmed",
        "booked_at": REFERENCE_NOW - timedelta(days=30),
        "taxes_amount": "40.00",
    }
    return data | changes
