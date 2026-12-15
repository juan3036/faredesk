from pathlib import Path

import pytest

from booking_data import booking_data
from faredesk.booking import Booking
from faredesk.seed import SeedError, load_bookings


def test_load_bookings_round_trip(tmp_path: Path) -> None:
    booking = Booking.model_validate(booking_data())
    path = tmp_path / "bookings.jsonl"
    path.write_text(f"{booking.model_dump_json()}\n\n", encoding="utf-8")

    assert load_bookings(path) == [booking]


def test_invalid_line_is_reported_with_its_number(tmp_path: Path) -> None:
    valid = Booking.model_validate(booking_data()).model_dump_json()
    path = tmp_path / "bookings.jsonl"
    path.write_text(f"{valid}\n{{}}\n", encoding="utf-8")

    with pytest.raises(SeedError, match="line 2"):
        load_bookings(path)


def test_missing_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(SeedError, match="Could not read"):
        load_bookings(tmp_path / "missing.jsonl")
