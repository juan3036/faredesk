"""Decision and amount for a change or refund request, following docs/domain.md.

Pure functions: no LLM, no I/O and no clock. The caller passes `now` (REFERENCE_NOW in tests and
in the tool), so the same inputs always give the same result.

The booking is the source of truth for facts (airline cancellation, schedule change, no-show).
The flags of PenaltyRequest are what the customer claims; a claim the booking does not show is
escalated (E02) instead of being trusted.
"""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from faredesk.booking import Booking, BookingStatus, CancelledBy, FareFamily, TravelOutcome
from faredesk.policy import rule_refs as refs
from faredesk.policy.rule_refs import RuleRef
from faredesk.reference import is_international

CURRENCY = "USD"
CENT = Decimal("0.01")
ZERO = Decimal("0.00")
HALF = Decimal("0.50")
CLASSIC_CHANGE_FEE = Decimal("75.00")

GRACE_WINDOW = timedelta(hours=24)
GRACE_MIN_ADVANCE = timedelta(hours=168)
SEVEN_DAYS = timedelta(hours=168)
ONE_DAY = timedelta(hours=24)
DOMESTIC_SCHEDULE_THRESHOLD = timedelta(hours=3)
INTERNATIONAL_SCHEDULE_THRESHOLD = timedelta(hours=6)


class RequestType(StrEnum):
    CHANGE = "change"
    REFUND = "refund"


class Decision(StrEnum):
    APPROVE = "approve"
    DENY = "deny"
    ESCALATE = "escalate"


class RuleId(StrEnum):
    """Rule IDs of docs/domain.md that this module can apply. Internal: not a customer citation."""

    R01 = "R01"
    R02 = "R02"
    R03 = "R03"
    R04 = "R04"
    R05 = "R05"
    R06 = "R06"
    R07 = "R07"
    R08 = "R08"
    R09 = "R09"
    R10 = "R10"
    R11 = "R11"
    R12 = "R12"
    R13 = "R13"
    R14 = "R14"
    R19 = "R19"
    R20 = "R20"
    R21 = "R21"
    R22 = "R22"
    R23 = "R23"
    R24 = "R24"
    E02 = "E02"
    E03 = "E03"
    E07 = "E07"


class PenaltyRequest(BaseModel):
    """What the customer asks for and what they claim about the booking."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request_type: RequestType
    requested_new_date: date | None = None
    # Price of the new flight, needed to compute the fare difference of a change; None if unknown.
    new_price: Decimal | None = Field(default=None, ge=0, max_digits=10, decimal_places=2)
    # Claims of the customer, checked against the booking.
    airline_cancelled: bool = False
    schedule_change_hours: Decimal | None = Field(default=None, gt=0)
    medical_reason: bool = False
    no_show: bool = False

    @model_validator(mode="after")
    def check_change_fields(self) -> Self:
        is_change = self.request_type == RequestType.CHANGE
        if not is_change and (self.new_price is not None or self.requested_new_date is not None):
            raise ValueError("new_price and requested_new_date apply only to a change request")
        return self


class PenaltyResult(BaseModel):
    """The decision and its amounts. Amounts are None when escalated: nothing is promised."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    decision: Decision
    rule_id: RuleId
    refund_amount: Decimal | None
    # Total to charge for a change: change fee plus fare difference.
    change_fee: Decimal | None
    currency: str
    rule_refs: list[RuleRef]
    explanation: str

    @model_validator(mode="after")
    def check_amounts(self) -> Self:
        amounts = (self.refund_amount, self.change_fee)
        if self.decision == Decision.ESCALATE:
            if any(amount is not None for amount in amounts):
                raise ValueError("an escalated result carries no amount")
        elif any(amount is None or amount < 0 for amount in amounts):
            raise ValueError("an approved or denied result needs both amounts, never negative")
        return self


Step = Callable[[Booking, PenaltyRequest, datetime], PenaltyResult | None]


# --- Amounts -------------------------------------------------------------------------------


def money(amount: Decimal) -> Decimal:
    """Round to cents, half up (docs/domain.md: amounts rounded to 2 decimals)."""
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def base_fare(booking: Booking) -> Decimal:
    return booking.ticket_price - booking.taxes_amount


def taxes_plus_half_base_fare(booking: Booking) -> Decimal:
    return money(booking.taxes_amount + HALF * base_fare(booking))


def fare_difference(booking: Booking, new_price: Decimal) -> Decimal:
    """max(0, new_price - ticket_price): a cheaper flight is not refunded."""
    return money(max(ZERO, new_price - booking.ticket_price))


# --- Time ----------------------------------------------------------------------------------


def time_to_departure(booking: Booking, now: datetime) -> timedelta:
    return booking.departure_at - now


def has_departed(booking: Booking, now: datetime) -> bool:
    """Refunds and changes need more than 0 hours to departure, so departure time counts."""
    return time_to_departure(booking, now) <= timedelta(0)


def in_grace_window(booking: Booking, now: datetime) -> bool:
    """Both conditions: request within 24 h of purchase, flight 168 h or more away at purchase."""
    requested_in_time = now - booking.booked_at <= GRACE_WINDOW
    bought_in_advance = booking.departure_at - booking.booked_at >= GRACE_MIN_ADVANCE
    return requested_in_time and bought_in_advance


# --- Facts from the booking ------------------------------------------------------------------


def is_airline_cancellation(booking: Booking) -> bool:
    return booking.status == BookingStatus.CANCELLED and booking.cancelled_by == CancelledBy.AIRLINE


def is_passenger_cancellation(booking: Booking) -> bool:
    return (
        booking.status == BookingStatus.CANCELLED and booking.cancelled_by == CancelledBy.PASSENGER
    )


def schedule_shift(booking: Booking) -> timedelta | None:
    """How far the airline moved the departure, or None if it did not move it."""
    if booking.airline_original_departure_at is None:
        return None
    return abs(booking.departure_at - booking.airline_original_departure_at)


def is_significant_schedule_change(booking: Booking) -> bool:
    """3 h or more on a domestic flight, 6 h or more on an international one."""
    shift = schedule_shift(booking)
    if shift is None:
        return False
    international = is_international(booking.origin, booking.destination)
    threshold = INTERNATIONAL_SCHEDULE_THRESHOLD if international else DOMESTIC_SCHEDULE_THRESHOLD
    return shift >= threshold


# --- Result builders -----------------------------------------------------------------------


def approve_refund(
    amount: Decimal, rule_id: RuleId, rule_refs: list[RuleRef], explanation: str
) -> PenaltyResult:
    return PenaltyResult(
        decision=Decision.APPROVE,
        rule_id=rule_id,
        refund_amount=money(amount),
        change_fee=ZERO,
        currency=CURRENCY,
        rule_refs=rule_refs,
        explanation=explanation,
    )


def approve_change(
    charge: Decimal, rule_id: RuleId, rule_refs: list[RuleRef], explanation: str
) -> PenaltyResult:
    return PenaltyResult(
        decision=Decision.APPROVE,
        rule_id=rule_id,
        refund_amount=ZERO,
        change_fee=money(charge),
        currency=CURRENCY,
        rule_refs=rule_refs,
        explanation=explanation,
    )


def deny(rule_id: RuleId, rule_refs: list[RuleRef], explanation: str) -> PenaltyResult:
    return PenaltyResult(
        decision=Decision.DENY,
        rule_id=rule_id,
        refund_amount=ZERO,
        change_fee=ZERO,
        currency=CURRENCY,
        rule_refs=rule_refs,
        explanation=explanation,
    )


def escalate(rule_id: RuleId, rule_refs: list[RuleRef], explanation: str) -> PenaltyResult:
    return PenaltyResult(
        decision=Decision.ESCALATE,
        rule_id=rule_id,
        refund_amount=None,
        change_fee=None,
        currency=CURRENCY,
        rule_refs=rule_refs,
        explanation=explanation,
    )


def change_target(request: PenaltyRequest) -> str:
    """' to 2027-01-12' when the customer gave a new date, otherwise empty."""
    if request.requested_new_date is None:
        return ""
    return f" to {request.requested_new_date.isoformat()}"


def pending_difference_note(request: PenaltyRequest) -> str:
    if request.new_price is None:
        return "; the fare difference is still to be calculated"
    return ""


# --- Steps, in the order of precedence of docs/domain.md section 3 ---------------------------


def check_claims(booking: Booking, request: PenaltyRequest, now: datetime) -> PenaltyResult | None:
    """E02: the customer claims an event that the booking does not show."""
    contradictions: list[str] = []
    if request.airline_cancelled and not is_airline_cancellation(booking):
        contradictions.append("an airline cancellation")
    if request.schedule_change_hours is not None and schedule_shift(booking) is None:
        contradictions.append("an airline schedule change")
    if request.no_show and booking.travel_outcome != TravelOutcome.NO_SHOW:
        contradictions.append("a no-show")
    if not contradictions:
        return None
    claimed = " and ".join(contradictions)
    return escalate(
        RuleId.E02, [], f"The customer reports {claimed}, but the booking does not show it."
    )


def apply_airline_event(
    booking: Booking, request: PenaltyRequest, now: datetime
) -> PenaltyResult | None:
    """R11 to R14: an airline cancellation or significant schedule change overrides the rest."""
    if is_airline_cancellation(booking):
        event_ref, event = refs.AIRLINE_CANCELLATION, "The airline cancelled the flight"
        refund_rule, change_rule = RuleId.R11, RuleId.R12
    elif is_significant_schedule_change(booking):
        event_ref, event = (
            refs.SIGNIFICANT_SCHEDULE_CHANGE,
            "The airline significantly moved the flight",
        )
        refund_rule, change_rule = RuleId.R13, RuleId.R14
    else:
        return None
    if request.request_type == RequestType.REFUND:
        return approve_refund(
            booking.ticket_price,
            refund_rule,
            [event_ref, refs.AIRLINE_EVENT_REFUND],
            f"{event}, so the passenger is refunded the full ticket price.",
        )
    return approve_change(
        ZERO,
        change_rule,
        [event_ref, refs.AIRLINE_EVENT_CHANGE],
        f"{event}, so the passenger may change the flight{change_target(request)} at no charge.",
    )


def apply_always_escalated(
    booking: Booking, request: PenaltyRequest, now: datetime
) -> PenaltyResult | None:
    """E03: a medical reason is escalated even when the fare would allow the request."""
    if request.medical_reason:
        return escalate(
            RuleId.E03, [], "The customer mentions a medical reason, so a person must decide."
        )
    return None


def apply_after_departure(
    booking: Booking, request: PenaltyRequest, now: datetime
) -> PenaltyResult | None:
    """R19, R22 to R24: the flight was flown or the passenger did not show up."""
    is_refund = request.request_type == RequestType.REFUND
    if booking.travel_outcome == TravelOutcome.FLOWN:
        ref = refs.FLOWN_REFUND if is_refund else refs.FLOWN_CHANGE
        return deny(
            RuleId.R19, [ref], "The flight was already flown, so it cannot be changed or refunded."
        )
    if booking.travel_outcome != TravelOutcome.NO_SHOW:
        return None
    if booking.fare_family != FareFamily.FLEX:
        return deny(
            RuleId.R22,
            [refs.NO_SHOW_BASIC_CLASSIC],
            f"After a no-show on the {booking.fare_family} fare, no change or refund is available.",
        )
    if is_refund:
        return approve_refund(
            booking.taxes_amount,
            RuleId.R23,
            [refs.NO_SHOW_FLEX_REFUND],
            "After a no-show on the Flex fare, only the taxes and fees are refunded.",
        )
    return deny(
        RuleId.R24,
        [refs.NO_SHOW_FLEX_CHANGE],
        "After a no-show on the Flex fare, no change is available.",
    )


def apply_passenger_cancellation(
    booking: Booking, request: PenaltyRequest, now: datetime
) -> PenaltyResult | None:
    """R20 and R21: the passenger already cancelled the booking."""
    if not is_passenger_cancellation(booking):
        return None
    if request.request_type == RequestType.CHANGE:
        return deny(
            RuleId.R20,
            [refs.PASSENGER_CANCELLED_CHANGE],
            "The passenger already cancelled the booking, so it cannot be changed.",
        )
    return escalate(
        RuleId.R21,
        [refs.PASSENGER_CANCELLED_REFUND],
        "The passenger already cancelled the booking and a refund may be in process, "
        "so a person must review it.",
    )


def apply_departed_without_outcome(
    booking: Booking, request: PenaltyRequest, now: datetime
) -> PenaltyResult | None:
    """E07: the flight departed but the booking records neither a flight nor a no-show.

    Voluntary changes and refunds need more than 0 hours to departure, and the after-departure
    rules need a travel outcome, so no rule covers this case.
    """
    if has_departed(booking, now):
        return escalate(
            RuleId.E07,
            [],
            "The flight has departed and the booking does not say whether it was flown, "
            "so no rule covers the request.",
        )
    return None


def apply_grace_window(
    booking: Booking, request: PenaltyRequest, now: datetime
) -> PenaltyResult | None:
    """R01 and R02: within 24 h of a purchase made 168 h or more before departure."""
    if not in_grace_window(booking, now):
        return None
    if request.request_type == RequestType.REFUND:
        return approve_refund(
            booking.ticket_price,
            RuleId.R01,
            [refs.GRACE_WINDOW_REFUND],
            "The request is within the 24-hour grace window, so the full ticket price is refunded.",
        )
    charge = ZERO if request.new_price is None else fare_difference(booking, request.new_price)
    return approve_change(
        charge,
        RuleId.R02,
        [refs.GRACE_WINDOW_CHANGE, refs.GRACE_WINDOW_FARE_DIFFERENCE],
        f"Within the 24-hour grace window the change{change_target(request)} has no fee, "
        f"only the fare difference{pending_difference_note(request)}.",
    )


def apply_fare_change(booking: Booking, request: PenaltyRequest) -> PenaltyResult:
    """R03 to R05: voluntary change before departure."""
    if booking.fare_family == FareFamily.BASIC:
        return deny(
            RuleId.R03,
            [refs.BASIC_CHANGE_NOT_PERMITTED],
            "The Basic fare does not permit voluntary changes.",
        )
    difference = ZERO if request.new_price is None else fare_difference(booking, request.new_price)
    note = pending_difference_note(request)
    target = change_target(request)
    if booking.fare_family == FareFamily.CLASSIC:
        difference_ref = (
            refs.CLASSIC_NEW_PRICE_UNKNOWN
            if request.new_price is None
            else refs.CLASSIC_FARE_DIFFERENCE
        )
        return approve_change(
            CLASSIC_CHANGE_FEE + difference,
            RuleId.R04,
            [refs.CLASSIC_CHANGE_AMOUNT, difference_ref],
            f"On the Classic fare the change{target} costs USD 75 plus the fare difference{note}.",
        )
    difference_ref = (
        refs.FLEX_NEW_PRICE_UNKNOWN if request.new_price is None else refs.FLEX_FARE_DIFFERENCE
    )
    return approve_change(
        difference,
        RuleId.R05,
        [refs.FLEX_CHANGE_AMOUNT, difference_ref],
        f"On the Flex fare the change{target} has no fee, only the fare difference{note}.",
    )


def apply_fare_refund(booking: Booking, now: datetime) -> PenaltyResult:
    """R06 to R10: voluntary refund before departure, by time to departure."""
    remaining = time_to_departure(booking, now)
    if booking.fare_family == FareFamily.BASIC:
        return approve_refund(
            booking.taxes_amount,
            RuleId.R06,
            [refs.BASIC_REFUND_AMOUNT],
            "The Basic fare refunds only the taxes and fees.",
        )
    if booking.fare_family == FareFamily.CLASSIC:
        if remaining >= SEVEN_DAYS:
            return approve_refund(
                taxes_plus_half_base_fare(booking),
                RuleId.R07,
                [refs.CLASSIC_REFUND_AMOUNT],
                "On the Classic fare, 7 days or more before departure, the taxes and fees "
                "plus 50% of the base fare are refunded.",
            )
        return approve_refund(
            booking.taxes_amount,
            RuleId.R08,
            [refs.CLASSIC_REFUND_AMOUNT],
            "On the Classic fare, less than 7 days before departure, only the taxes and fees "
            "are refunded.",
        )
    if remaining >= ONE_DAY:
        return approve_refund(
            booking.ticket_price,
            RuleId.R09,
            [refs.FLEX_REFUND_AMOUNT],
            "On the Flex fare, 24 hours or more before departure, the full ticket price is "
            "refunded.",
        )
    return approve_refund(
        taxes_plus_half_base_fare(booking),
        RuleId.R10,
        [refs.FLEX_REFUND_AMOUNT],
        "On the Flex fare, less than 24 hours before departure, the taxes and fees plus 50% "
        "of the base fare are refunded.",
    )


def apply_fare_rules(booking: Booking, request: PenaltyRequest, now: datetime) -> PenaltyResult:
    if request.request_type == RequestType.CHANGE:
        return apply_fare_change(booking, request)
    return apply_fare_refund(booking, now)


STEPS: tuple[Step, ...] = (
    check_claims,
    apply_airline_event,
    apply_always_escalated,
    apply_after_departure,
    apply_passenger_cancellation,
    apply_departed_without_outcome,
    apply_grace_window,
)


def calculate_penalty(booking: Booking, request: PenaltyRequest, now: datetime) -> PenaltyResult:
    """Apply the first rule that matches, in the order of docs/domain.md section 3."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if now < booking.booked_at:
        raise ValueError("now cannot be before the booking was made")
    if booking.currency != CURRENCY:
        raise ValueError(f"Only {CURRENCY} bookings are supported, got {booking.currency!r}")
    for step in STEPS:
        result = step(booking, request, now)
        if result is not None:
            return result
    return apply_fare_rules(booking, request, now)
