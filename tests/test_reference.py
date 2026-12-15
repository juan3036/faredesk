import pytest

from faredesk.reference import AIRPORT_COUNTRY, is_international


@pytest.mark.parametrize(
    ("origin", "destination", "expected"),
    [
        ("BOG", "MDE", False),
        ("LIM", "CUZ", False),
        ("BOG", "LIM", True),
        ("SCL", "EZE", True),
    ],
)
def test_is_international(origin: str, destination: str, expected: bool) -> None:
    assert is_international(origin, destination) is expected


def test_unknown_airport_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown airport 'XXX'"):
        is_international("BOG", "XXX")


def test_there_are_eight_airports_with_domestic_routes() -> None:
    assert len(AIRPORT_COUNTRY) == 8
    assert len(set(AIRPORT_COUNTRY.values())) < len(AIRPORT_COUNTRY)
