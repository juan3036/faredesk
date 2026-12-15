"""Generate the fictional bookings in data/bookings.jsonl and docs/scenarios.md.

The output is deterministic: a fixed random seed and REFERENCE_NOW instead of the clock.
Run it with: uv run python scripts/generate_bookings.py
"""

import random
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from faredesk.booking import Booking, BookingStatus, CancelledBy, FareFamily, TravelOutcome
from faredesk.reference import AIRPORT_COUNTRY, REFERENCE_NOW, is_international

SEED = 42
BOOKING_COUNT = 50
FARE_COUNTS = {FareFamily.BASIC: 20, FareFamily.CLASSIC: 20, FareFamily.FLEX: 10}

PNR_LENGTH = 6
PNR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # Without 0/O and 1/I.

FIRST_NAMES = ["Ana", "Carlos", "Diana", "Felipe", "Lucia", "Mateo", "Sofia", "Tomas", "Valeria"]
LAST_NAMES = ["Alvarez", "Castro", "Diaz", "Gomez", "Herrera", "Mendoza", "Rojas", "Vargas"]

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
BOOKINGS_PATH = REPOSITORY_ROOT / "data" / "bookings.jsonl"
SCENARIOS_PATH = REPOSITORY_ROOT / "docs" / "scenarios.md"


class Scenario(BaseModel):
    """A case that must exist in the data. Times are relative to REFERENCE_NOW."""

    model_config = ConfigDict(frozen=True)

    key: str
    description: str
    fare_family: FareFamily
    departs_in: timedelta
    booked_ago: timedelta = timedelta(days=20)
    route: tuple[str, str] = ("BOG", "LIM")
    status: BookingStatus = BookingStatus.CONFIRMED
    cancelled_by: CancelledBy | None = None
    moved_by: timedelta | None = None
    travel_outcome: TravelOutcome | None = None


class Dataset(BaseModel):
    """Generated bookings and the PNR that represents each scenario."""

    bookings: list[Booking]
    scenario_pnrs: dict[str, str]


SCENARIOS = [
    Scenario(
        key="grace_window",
        description="Bought less than 24 h ago, departing in 7 days or more",
        fare_family=FareFamily.BASIC,
        departs_in=timedelta(days=30),
        booked_ago=timedelta(hours=5),
    ),
    Scenario(
        key="flex_departs_within_24h",
        description="Flex departing in less than 24 h",
        fare_family=FareFamily.FLEX,
        departs_in=timedelta(hours=10),
    ),
    Scenario(
        key="classic_168h_or_more",
        description="Classic departing in 168 h or more",
        fare_family=FareFamily.CLASSIC,
        departs_in=timedelta(days=20),
    ),
    Scenario(
        key="classic_under_168h",
        description="Classic departing in less than 168 h",
        fare_family=FareFamily.CLASSIC,
        departs_in=timedelta(days=3),
    ),
    Scenario(
        key="cancelled_by_passenger",
        description="Cancelled by the passenger",
        fare_family=FareFamily.CLASSIC,
        departs_in=timedelta(days=15),
        status=BookingStatus.CANCELLED,
        cancelled_by=CancelledBy.PASSENGER,
    ),
    Scenario(
        key="cancelled_by_airline",
        description="Cancelled by the airline",
        fare_family=FareFamily.BASIC,
        departs_in=timedelta(days=12),
        status=BookingStatus.CANCELLED,
        cancelled_by=CancelledBy.AIRLINE,
    ),
    Scenario(
        key="domestic_significant_change",
        description="Domestic schedule change of 3 h or more",
        fare_family=FareFamily.BASIC,
        departs_in=timedelta(days=18),
        route=("BOG", "MDE"),
        status=BookingStatus.CHANGED,
        moved_by=timedelta(hours=4),
    ),
    Scenario(
        key="domestic_minor_change",
        description="Domestic schedule change under 3 h",
        fare_family=FareFamily.CLASSIC,
        departs_in=timedelta(days=25),
        route=("LIM", "CUZ"),
        status=BookingStatus.CHANGED,
        moved_by=timedelta(hours=1, minutes=30),
    ),
    Scenario(
        key="international_significant_change",
        description="International schedule change of 6 h or more",
        fare_family=FareFamily.FLEX,
        departs_in=timedelta(days=40),
        route=("BOG", "MEX"),
        status=BookingStatus.CHANGED,
        moved_by=timedelta(hours=8),
    ),
    Scenario(
        key="international_minor_change",
        description="International schedule change under 6 h",
        fare_family=FareFamily.BASIC,
        departs_in=timedelta(days=35),
        route=("SCL", "EZE"),
        status=BookingStatus.CHANGED,
        moved_by=timedelta(hours=4),
    ),
    Scenario(
        key="no_show_basic",
        description="No-show on Basic",
        fare_family=FareFamily.BASIC,
        departs_in=timedelta(days=-4),
        travel_outcome=TravelOutcome.NO_SHOW,
    ),
    Scenario(
        key="no_show_flex",
        description="No-show on Flex",
        fare_family=FareFamily.FLEX,
        departs_in=timedelta(days=-2),
        travel_outcome=TravelOutcome.NO_SHOW,
    ),
    Scenario(
        key="flown",
        description="Flight already flown",
        fare_family=FareFamily.CLASSIC,
        departs_in=timedelta(days=-7),
        travel_outcome=TravelOutcome.FLOWN,
    ),
]


def random_pnr(used: set[str]) -> str:
    """Return a PNR that has not been used yet and remember it."""
    while True:
        pnr = "".join(random.choices(PNR_ALPHABET, k=PNR_LENGTH))
        if pnr not in used:
            used.add(pnr)
            return pnr


def random_prices(origin: str, destination: str) -> tuple[Decimal, Decimal]:
    """Return (ticket_price, taxes_amount) in USD. The ticket price includes the taxes."""
    low, high = (18_000, 75_000) if is_international(origin, destination) else (4_000, 18_000)
    base_cents = random.randint(low, high)
    taxes_cents = base_cents * random.randint(12, 20) // 100
    return Decimal(base_cents + taxes_cents).scaleb(-2), Decimal(taxes_cents).scaleb(-2)


def random_duration(shortest: timedelta, longest: timedelta) -> timedelta:
    """Return a random duration between two limits, in whole minutes."""
    minute = timedelta(minutes=1)
    return random.randint(shortest // minute, longest // minute) * minute


def build_booking(
    *,
    pnr: str,
    fare_family: FareFamily,
    route: tuple[str, str],
    departure_at: datetime,
    booked_at: datetime,
    status: BookingStatus,
    cancelled_by: CancelledBy | None,
    moved_by: timedelta | None,
    travel_outcome: TravelOutcome | None,
) -> Booking:
    """Add a fictional passenger and prices to the given flight data."""
    origin, destination = route
    first, last = random.choice(FIRST_NAMES), random.choice(LAST_NAMES)
    ticket_price, taxes_amount = random_prices(origin, destination)
    return Booking(
        pnr=pnr,
        passenger_name=f"{first} {last}",
        email=f"{first}.{last}@example.com".lower(),
        fare_family=fare_family,
        origin=origin,
        destination=destination,
        departure_at=departure_at,
        ticket_price=ticket_price,
        currency="USD",
        status=status,
        booked_at=booked_at,
        taxes_amount=taxes_amount,
        cancelled_by=cancelled_by,
        # The airline delayed the flight, so the original departure was earlier.
        airline_original_departure_at=None if moved_by is None else departure_at - moved_by,
        travel_outcome=travel_outcome,
    )


def build_scenario_booking(scenario: Scenario, pnr: str) -> Booking:
    """Build the booking that represents one scenario."""
    departure_at = REFERENCE_NOW + scenario.departs_in
    return build_booking(
        pnr=pnr,
        fare_family=scenario.fare_family,
        route=scenario.route,
        departure_at=departure_at,
        booked_at=min(REFERENCE_NOW, departure_at) - scenario.booked_ago,
        status=scenario.status,
        cancelled_by=scenario.cancelled_by,
        moved_by=scenario.moved_by,
        travel_outcome=scenario.travel_outcome,
    )


def build_random_booking(fare_family: FareFamily, pnr: str) -> Booking:
    """Build a filler booking. Airline changes and cancellations only come from scenarios."""
    origin, destination = random.sample(list(AIRPORT_COUNTRY), k=2)
    departure_at = REFERENCE_NOW + random_duration(timedelta(days=-10), timedelta(days=90))
    booked_at = min(REFERENCE_NOW, departure_at) - random_duration(
        timedelta(days=2), timedelta(days=60)
    )

    status = BookingStatus.CONFIRMED
    cancelled_by = None
    travel_outcome = None
    if departure_at < REFERENCE_NOW:
        travel_outcome = random.choices(list(TravelOutcome), weights=[85, 15])[0]
    else:
        status = random.choices(list(BookingStatus), weights=[80, 10, 10])[0]
        if status == BookingStatus.CANCELLED:
            cancelled_by = CancelledBy.PASSENGER

    return build_booking(
        pnr=pnr,
        fare_family=fare_family,
        route=(origin, destination),
        departure_at=departure_at,
        booked_at=booked_at,
        status=status,
        cancelled_by=cancelled_by,
        moved_by=None,
        travel_outcome=travel_outcome,
    )


def generate_bookings() -> Dataset:
    """Build one booking per scenario and fill the rest at random."""
    random.seed(SEED)
    used_pnrs: set[str] = set()
    bookings: list[Booking] = []
    scenario_pnrs: dict[str, str] = {}

    for scenario in SCENARIOS:
        booking = build_scenario_booking(scenario, random_pnr(used_pnrs))
        bookings.append(booking)
        scenario_pnrs[scenario.key] = booking.pnr

    # The fares still missing to reach the target distribution.
    remaining = Counter(FARE_COUNTS) - Counter(scenario.fare_family for scenario in SCENARIOS)
    fares = list(remaining.elements())
    random.shuffle(fares)
    bookings += [build_random_booking(fare, random_pnr(used_pnrs)) for fare in fares]

    return Dataset(bookings=bookings, scenario_pnrs=scenario_pnrs)


def render_bookings(bookings: list[Booking]) -> str:
    """Serialize the bookings as JSON Lines."""
    return "".join(f"{booking.model_dump_json()}\n" for booking in bookings)


def render_scenarios(scenario_pnrs: dict[str, str]) -> str:
    """Build the Markdown table that maps each scenario to its PNR."""
    rows = "".join(f"| {s.description} | {scenario_pnrs[s.key]} |\n" for s in SCENARIOS)
    return (
        "# Test scenarios\n\n"
        "Generated by `scripts/generate_bookings.py`. Do not edit by hand.\n\n"
        f"All times are relative to `REFERENCE_NOW` ({REFERENCE_NOW.isoformat()}).\n\n"
        "| Scenario | PNR |\n"
        "|---|---|\n"
        f"{rows}"
    )


def main() -> None:
    """Write the generated files."""
    dataset = generate_bookings()
    BOOKINGS_PATH.parent.mkdir(exist_ok=True)
    BOOKINGS_PATH.write_text(render_bookings(dataset.bookings), encoding="utf-8", newline="\n")
    SCENARIOS_PATH.write_text(
        render_scenarios(dataset.scenario_pnrs), encoding="utf-8", newline="\n"
    )
    print(f"Wrote {len(dataset.bookings)} bookings to {BOOKINGS_PATH}")


if __name__ == "__main__":
    main()
