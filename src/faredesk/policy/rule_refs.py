"""Sections of the conditions-of-carriage documents (data/fare_rules/) that justify a decision.

These are the documents that search_rules indexes; doc_id is the file name without .md and
section_number is the number of the heading, exactly as the chunker stores them. docs/domain.md
is never cited here: it is the internal source of the logic, not a document customers read.

Domain rules with no section in these documents (the escalations of docs/domain.md section 9,
which is internal policy) have no constant; their results carry an empty list of references.
"""

from pydantic import BaseModel, ConfigDict


class RuleRef(BaseModel):
    """One section of one conditions-of-carriage document."""

    model_config = ConfigDict(frozen=True)

    doc_id: str
    section_number: str


# 24-hour grace window (all fares).
GRACE_WINDOW_REFUND = RuleRef(doc_id="special_grace_window", section_number="3.1")
GRACE_WINDOW_CHANGE = RuleRef(doc_id="special_grace_window", section_number="3.2")
GRACE_WINDOW_FARE_DIFFERENCE = RuleRef(doc_id="special_grace_window", section_number="3.3")

# Basic fare.
BASIC_CHANGE_NOT_PERMITTED = RuleRef(doc_id="fare_basic", section_number="3.1")
BASIC_REFUND_AMOUNT = RuleRef(doc_id="fare_basic", section_number="4.2")

# Classic fare.
CLASSIC_CHANGE_AMOUNT = RuleRef(doc_id="fare_classic", section_number="3.2")
CLASSIC_FARE_DIFFERENCE = RuleRef(doc_id="fare_classic", section_number="3.3")
CLASSIC_NEW_PRICE_UNKNOWN = RuleRef(doc_id="fare_classic", section_number="3.4")
CLASSIC_REFUND_AMOUNT = RuleRef(doc_id="fare_classic", section_number="4.2")

# Flex fare.
FLEX_CHANGE_AMOUNT = RuleRef(doc_id="fare_flex", section_number="3.2")
FLEX_FARE_DIFFERENCE = RuleRef(doc_id="fare_flex", section_number="3.3")
FLEX_NEW_PRICE_UNKNOWN = RuleRef(doc_id="fare_flex", section_number="3.4")
FLEX_REFUND_AMOUNT = RuleRef(doc_id="fare_flex", section_number="4.2")

# Changes made by the airline (all fares).
AIRLINE_CANCELLATION = RuleRef(doc_id="special_airline_changes", section_number="2.1")
SIGNIFICANT_SCHEDULE_CHANGE = RuleRef(doc_id="special_airline_changes", section_number="2.2")
AIRLINE_EVENT_REFUND = RuleRef(doc_id="special_airline_changes", section_number="3.1")
AIRLINE_EVENT_CHANGE = RuleRef(doc_id="special_airline_changes", section_number="3.2")

# Flights already flown, no-shows and bookings cancelled by the passenger (all fares).
FLOWN_CHANGE = RuleRef(doc_id="special_after_departure", section_number="2.1")
FLOWN_REFUND = RuleRef(doc_id="special_after_departure", section_number="2.2")
NO_SHOW_BASIC_CLASSIC = RuleRef(doc_id="special_after_departure", section_number="3.1")
NO_SHOW_FLEX_REFUND = RuleRef(doc_id="special_after_departure", section_number="3.2")
NO_SHOW_FLEX_CHANGE = RuleRef(doc_id="special_after_departure", section_number="3.3")
PASSENGER_CANCELLED_CHANGE = RuleRef(doc_id="special_after_departure", section_number="4.1")
PASSENGER_CANCELLED_REFUND = RuleRef(doc_id="special_after_departure", section_number="4.2")
