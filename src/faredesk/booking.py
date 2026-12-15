"""The booking model: one row of the bookings table."""

from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from faredesk.reference import REFERENCE_NOW

IATA_PATTERN = r"^[A-Z]{3}$"


class FareFamily(StrEnum):
    BASIC = "Basic"
    CLASSIC = "Classic"
    FLEX = "Flex"


class BookingStatus(StrEnum):
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    CHANGED = "changed"


class CancelledBy(StrEnum):
    PASSENGER = "passenger"
    AIRLINE = "airline"


class TravelOutcome(StrEnum):
    FLOWN = "flown"
    NO_SHOW = "no_show"


class Booking(BaseModel):
    """A booking. The validators repeat the CHECK constraints in db/init.sql.

    The rules that depend on REFERENCE_NOW exist only here, not in the database.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    pnr: str = Field(min_length=6, max_length=6)
    passenger_name: str
    email: str
    fare_family: FareFamily
    origin: str = Field(pattern=IATA_PATTERN)
    destination: str = Field(pattern=IATA_PATTERN)
    departure_at: AwareDatetime
    ticket_price: Decimal = Field(max_digits=10, decimal_places=2)
    currency: str
    status: BookingStatus
    booked_at: AwareDatetime
    taxes_amount: Decimal = Field(max_digits=10, decimal_places=2)
    cancelled_by: CancelledBy | None = None
    airline_original_departure_at: AwareDatetime | None = None
    travel_outcome: TravelOutcome | None = None

    @model_validator(mode="after")
    def check_taxes_amount(self) -> Self:
        if not 0 <= self.taxes_amount <= self.ticket_price:
            raise ValueError("taxes_amount must be between 0 and ticket_price")
        return self

    @model_validator(mode="after")
    def check_cancelled_by(self) -> Self:
        if (self.cancelled_by is not None) != (self.status == BookingStatus.CANCELLED):
            raise ValueError("cancelled_by must be set if and only if status is 'cancelled'")
        return self

    @model_validator(mode="after")
    def check_airline_change(self) -> Self:
        moved = self.airline_original_departure_at is not None
        if moved and self.status != BookingStatus.CHANGED:
            raise ValueError("airline_original_departure_at requires status 'changed'")
        return self

    @model_validator(mode="after")
    def check_travel_outcome(self) -> Self:
        cancelled = self.status == BookingStatus.CANCELLED
        departed = self.departure_at < REFERENCE_NOW
        if self.travel_outcome is not None:
            if cancelled:
                raise ValueError("a cancelled booking cannot have a travel_outcome")
            if not departed:
                raise ValueError("travel_outcome requires a departure before REFERENCE_NOW")
        elif departed and not cancelled:
            raise ValueError("a departed booking that is not cancelled needs a travel_outcome")
        return self

    @model_validator(mode="after")
    def check_booked_at(self) -> Self:
        if self.booked_at > self.departure_at:
            raise ValueError("booked_at cannot be after departure_at")
        if self.booked_at > REFERENCE_NOW:
            raise ValueError("booked_at cannot be after REFERENCE_NOW")
        return self
