"""Load bookings from a JSON Lines file into the database."""

from collections.abc import Sequence
from pathlib import Path

import psycopg
from psycopg import sql
from pydantic import ValidationError

from faredesk.booking import Booking


class SeedError(Exception):
    """The seed file could not be read or contains invalid data."""


def load_bookings(path: Path) -> list[Booking]:
    """Read and validate every booking before anything is written to the database."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise SeedError(f"Could not read {path}: {error}") from error

    bookings: list[Booking] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            bookings.append(Booking.model_validate_json(line))
        except ValidationError as error:
            raise SeedError(f"{path}, line {number}: {error}") from error
    return bookings


def build_upsert_query() -> sql.Composed:
    """Build an insert that overwrites the row when the PNR already exists."""
    columns = list(Booking.model_fields)
    updates = [
        sql.SQL("{column} = EXCLUDED.{column}").format(column=sql.Identifier(column))
        for column in columns
        if column != "pnr"
    ]
    return sql.SQL(
        "INSERT INTO bookings ({columns}) VALUES ({values}) "
        "ON CONFLICT (pnr) DO UPDATE SET {updates}"
    ).format(
        columns=sql.SQL(", ").join(map(sql.Identifier, columns)),
        values=sql.SQL(", ").join(map(sql.Placeholder, columns)),
        updates=sql.SQL(", ").join(updates),
    )


def upsert_bookings(connection: psycopg.Connection, bookings: Sequence[Booking]) -> None:
    """Insert or update all bookings in one transaction."""
    with connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(build_upsert_query(), [booking.model_dump() for booking in bookings])
