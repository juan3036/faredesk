import random
from collections import Counter
from collections.abc import Callable
from datetime import timedelta

import pytest

from faredesk.booking import Booking, BookingStatus, CancelledBy, FareFamily, TravelOutcome
from faredesk.reference import REFERENCE_NOW, is_international
from generate_bookings import (
    BOOKING_COUNT,
    BOOKINGS_PATH,
    FARE_COUNTS,
    SCENARIOS,
    SCENARIOS_PATH,
    generate_bookings,
    render_bookings,
    render_scenarios,
)

DAY = timedelta(hours=24)
WEEK = timedelta(hours=168)


def time_left(booking: Booking) -> timedelta:
    return booking.departure_at - REFERENCE_NOW


def is_upcoming_confirmed(booking: Booking) -> bool:
    """Confirmed, in the future and past the 24-hour grace window."""
    return (
        booking.status == BookingStatus.CONFIRMED
        and time_left(booking) > timedelta()
        and REFERENCE_NOW - booking.booked_at > DAY
    )


def schedule_change(booking: Booking, international: bool) -> timedelta:
    """Size of the airline change, or zero if it is not of the requested route type."""
    original = booking.airline_original_departure_at
    if original is None or is_international(booking.origin, booking.destination) != international:
        return timedelta()
    return abs(booking.departure_at - original)


# Written independently from the generator, from docs/domain.md.
CHECKS: dict[str, Callable[[Booking], bool]] = {
    "grace_window": lambda b: REFERENCE_NOW - b.booked_at < DAY and time_left(b) >= WEEK,
    "flex_departs_within_24h": lambda b: (
        is_upcoming_confirmed(b) and b.fare_family == FareFamily.FLEX and time_left(b) < DAY
    ),
    "classic_168h_or_more": lambda b: (
        is_upcoming_confirmed(b) and b.fare_family == FareFamily.CLASSIC and time_left(b) >= WEEK
    ),
    "classic_under_168h": lambda b: (
        is_upcoming_confirmed(b) and b.fare_family == FareFamily.CLASSIC and time_left(b) < WEEK
    ),
    "cancelled_by_passenger": lambda b: b.cancelled_by == CancelledBy.PASSENGER,
    "cancelled_by_airline": lambda b: b.cancelled_by == CancelledBy.AIRLINE,
    "domestic_significant_change": lambda b: schedule_change(b, False) >= timedelta(hours=3),
    "domestic_minor_change": lambda b: timedelta() < schedule_change(b, False) < timedelta(hours=3),
    "international_significant_change": lambda b: schedule_change(b, True) >= timedelta(hours=6),
    "international_minor_change": lambda b: (
        timedelta() < schedule_change(b, True) < timedelta(hours=6)
    ),
    "no_show_basic": lambda b: (
        b.travel_outcome == TravelOutcome.NO_SHOW and b.fare_family == FareFamily.BASIC
    ),
    "no_show_flex": lambda b: (
        b.travel_outcome == TravelOutcome.NO_SHOW and b.fare_family == FareFamily.FLEX
    ),
    "flown": lambda b: b.travel_outcome == TravelOutcome.FLOWN,
}


def test_same_result_twice() -> None:
    first = generate_bookings()
    random.seed(999)  # Outside use of the global generator must not change the result.

    assert generate_bookings() == first


def test_every_scenario_has_a_check() -> None:
    assert {scenario.key for scenario in SCENARIOS} == set(CHECKS)


@pytest.mark.parametrize("key", CHECKS)
def test_scenario_is_covered(key: str) -> None:
    dataset = generate_bookings()
    bookings = {booking.pnr: booking for booking in dataset.bookings}

    assert CHECKS[key](bookings[dataset.scenario_pnrs[key]])


def test_size_fares_and_unique_pnrs() -> None:
    bookings = generate_bookings().bookings

    assert len(bookings) == BOOKING_COUNT
    assert len({booking.pnr for booking in bookings}) == BOOKING_COUNT
    assert Counter(booking.fare_family for booking in bookings) == FARE_COUNTS


def test_departures_and_currency() -> None:
    for booking in generate_bookings().bookings:
        assert timedelta(days=-10) <= time_left(booking) <= timedelta(days=90)
        assert booking.currency == "USD"
        assert booking.origin != booking.destination


def test_committed_files_are_up_to_date() -> None:
    dataset = generate_bookings()

    assert BOOKINGS_PATH.read_text(encoding="utf-8") == render_bookings(dataset.bookings)
    assert SCENARIOS_PATH.read_text(encoding="utf-8") == render_scenarios(dataset.scenario_pnrs)
