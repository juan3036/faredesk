"""Fixed reference data: the current time of the system and the known airports."""

from datetime import datetime, timedelta, timezone

# Stands in for the current time, so that data and rules give the same result on any day.
REFERENCE_NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone(timedelta(hours=-5)))

# IATA airport code -> ISO 3166-1 alpha-2 country code.
AIRPORT_COUNTRY: dict[str, str] = {
    "BOG": "CO",
    "MDE": "CO",
    "LIM": "PE",
    "CUZ": "PE",
    "SCL": "CL",
    "EZE": "AR",
    "GRU": "BR",
    "MEX": "MX",
}


def get_country(airport: str) -> str:
    """Return the country of an airport, or raise ValueError if it is not in the table."""
    try:
        return AIRPORT_COUNTRY[airport]
    except KeyError:
        raise ValueError(f"Unknown airport '{airport}'.") from None


def is_international(origin: str, destination: str) -> bool:
    """Tell whether the origin and the destination are in different countries."""
    return get_country(origin) != get_country(destination)
