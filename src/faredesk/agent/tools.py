"""The tools of the agent: input models, functions, API definitions and the registry.

Each tool is a Pydantic input model plus a function. The definition sent to the API is generated
from the model, so the schema the model sees and the validation we run cannot drift apart.
Docstrings and field descriptions of the input models are part of that schema: they are prompt
text, written for the model.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal, NamedTuple, Self

import anthropic
import psycopg
from anthropic.types import ToolParam
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    WithJsonSchema,
    model_validator,
)

from faredesk.booking import Booking, FareFamily
from faredesk.db import fetch_booking
from faredesk.policy.penalty import (
    Decision,
    PenaltyRequest,
    PenaltyResult,
    RequestType,
    calculate_penalty,
)
from faredesk.rag.answer import format_rule
from faredesk.rag.search import QueryEmbedder, RetrievedChunk, search_rules
from faredesk.reference import REFERENCE_NOW


class ToolName(StrEnum):
    GET_BOOKING = "get_booking"
    SEARCH_FARE_RULES = "search_fare_rules"
    CALCULATE_PENALTY = "calculate_penalty"
    SUBMIT_PROPOSAL = "submit_proposal"


# --- Input models --------------------------------------------------------------------------

# Pydantic publishes a Decimal as "number or string"; the model only needs to see a number.
Money = Annotated[
    Decimal,
    Field(ge=0, max_digits=10, decimal_places=2),
    WithJsonSchema({"type": "number", "minimum": 0}),
]
Hours = Annotated[Decimal, Field(gt=0), WithJsonSchema({"type": "number", "exclusiveMinimum": 0})]
Pnr = Annotated[
    str,
    StringConstraints(strip_whitespace=True, to_upper=True, min_length=6, max_length=6),
    Field(description="Booking reference: 6 letters and digits, for example ABC234."),
]
NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GetBookingInput(ToolInput):
    pnr: Pnr


class SearchFareRulesInput(ToolInput):
    question: NonBlankStr = Field(
        description="One specific question about the rules, in any language, for example "
        "'What is the fee to change the date of a ticket?'."
    )
    fare_family: FareFamily | None = Field(
        description="Fare family of the booking. The rules that apply to every fare are always "
        "included. Use null only when the family is unknown."
    )


class CalculatePenaltyInput(ToolInput):
    pnr: Pnr
    request_type: RequestType = Field(description="What the customer asks for.")
    requested_new_date: date | None = Field(
        default=None, description="Only for a change: the new travel date, if the customer gave it."
    )
    new_price: Money | None = Field(
        default=None,
        description="Only for a change: total price in USD of the new flight. Leave it null if "
        "it is unknown; never estimate it.",
    )
    airline_cancelled: bool = Field(
        default=False, description="True if the customer says the airline cancelled the flight."
    )
    schedule_change_hours: Hours | None = Field(
        default=None,
        description="Hours by which the customer says the airline moved the flight; null if they "
        "do not mention it.",
    )
    medical_reason: bool = Field(
        default=False,
        description="True if the customer mentions a medical reason, with or without a "
        "certificate.",
    )
    no_show: bool = Field(
        default=False, description="True if the customer says they missed the flight."
    )


class RuleCitation(ToolInput):
    """One section of the fare rules."""

    doc_id: NonBlankStr = Field(description="doc_id of the document, for example fare_classic.")
    section: NonBlankStr = Field(description="Section number only, for example 4.2.")


class Confidence(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Proposal(ToolInput):
    """The agent's proposed resolution of the case, for a support agent to review."""

    decision: Decision = Field(
        description="approve: the rules allow the request. deny: the rules do not allow it. "
        "escalate: a person must decide."
    )
    refund_amount: Money | None = Field(
        description="Amount to refund. 0 if there is nothing to refund; null if and only if the "
        "decision is escalate."
    )
    change_fee: Money | None = Field(
        description="Total to charge for the change, fare difference included, as returned by "
        "calculate_penalty. 0 if there is no charge; null if and only if the decision is escalate."
    )
    currency: Literal["USD"]
    rule_citations: list[RuleCitation] = Field(
        description="Sections that justify the decision, only ones returned by calculate_penalty "
        "or search_fare_rules. At least one to approve or deny; may be empty to escalate."
    )
    customer_reply: NonBlankStr = Field(
        description="Draft reply to the customer, in the language of the customer's message. When "
        "escalating, say that a person will review the case and promise no amount or outcome."
    )
    internal_notes: NonBlankStr = Field(
        description="Notes in English for the support agent: the facts and rules behind the "
        "decision, and anything to verify. Never shown to the customer."
    )
    confidence: Confidence = Field(
        description="high: the booking and the rules settle the case. medium: a minor point was "
        "interpreted. low: information is missing or ambiguous."
    )

    @model_validator(mode="after")
    def check_amounts(self) -> Self:
        amounts = (self.refund_amount, self.change_fee)
        if self.decision == Decision.ESCALATE:
            if any(amount is not None for amount in amounts):
                raise ValueError("refund_amount and change_fee must be null to escalate")
        elif any(amount is None for amount in amounts):
            raise ValueError("refund_amount and change_fee are required to approve or deny")
        return self

    @model_validator(mode="after")
    def check_citations(self) -> Self:
        if self.decision != Decision.ESCALATE and not self.rule_citations:
            raise ValueError("rule_citations needs at least one section to approve or deny")
        return self


# --- Tool functions ------------------------------------------------------------------------


class ToolError(Exception):
    """An expected failure. Its message is sent to the model, so it says what to do next."""


@dataclass(frozen=True)
class ToolDependencies:
    """What the tools need from outside, injected so that tests need no database or embedder."""

    find_booking: Callable[[str], Booking | None]
    search_rules: Callable[[str, FareFamily | None], list[RetrievedChunk]]
    now: datetime


def database_dependencies(
    connection: psycopg.Connection, embedder: QueryEmbedder, now: datetime = REFERENCE_NOW
) -> ToolDependencies:
    """The real dependencies. The connection and the embedder are reused by every call."""
    return ToolDependencies(
        find_booking=lambda pnr: fetch_booking(connection, pnr),
        search_rules=lambda question, family: search_rules(
            question, family, embedder=embedder, connection=connection
        ),
        now=now,
    )


def require_booking(pnr: str, deps: ToolDependencies) -> Booking:
    booking = deps.find_booking(pnr)
    if booking is None:
        raise ToolError(
            f"No booking exists with PNR {pnr}. Check that it matches the customer's message "
            "exactly. If it does, do not guess another PNR: submit a proposal to escalate."
        )
    return booking


def run_get_booking(tool_input: GetBookingInput, deps: ToolDependencies) -> str:
    return require_booking(tool_input.pnr, deps).model_dump_json()


def run_search_fare_rules(tool_input: SearchFareRulesInput, deps: ToolDependencies) -> str:
    chunks = deps.search_rules(tool_input.question, tool_input.fare_family)
    if not chunks:
        raise ToolError(
            "The search returned no rules. Do not answer from memory: if the case depends on "
            "them, submit a proposal to escalate."
        )
    return "\n".join(format_rule(chunk) for chunk in chunks)


class PenaltyOutput(BaseModel):
    """PenaltyResult as the model reads it: citations in the shape that Proposal expects."""

    decision: Decision
    refund_amount: Decimal | None
    change_fee: Decimal | None
    currency: str
    rule_citations: list[RuleCitation]
    explanation: str

    @classmethod
    def from_result(cls, result: PenaltyResult) -> Self:
        return cls(
            decision=result.decision,
            refund_amount=result.refund_amount,
            change_fee=result.change_fee,
            currency=result.currency,
            rule_citations=[
                RuleCitation(doc_id=ref.doc_id, section=ref.section_number)
                for ref in result.rule_refs
            ],
            explanation=result.explanation,
        )


def run_calculate_penalty(tool_input: CalculatePenaltyInput, deps: ToolDependencies) -> str:
    """The booking is read here, not passed by the model, so its facts cannot be altered."""
    try:
        request = PenaltyRequest.model_validate(tool_input.model_dump(exclude={"pnr"}))
    except ValidationError as error:
        raise ToolError(describe_validation_error(error)) from error
    booking = require_booking(tool_input.pnr, deps)
    result = calculate_penalty(booking, request, deps.now)
    return PenaltyOutput.from_result(result).model_dump_json()


def run_submit_proposal(tool_input: Proposal, deps: ToolDependencies) -> str:
    """Nothing to execute: a valid Proposal is the end of the loop, which reads it."""
    return "Proposal submitted."


# --- Tools and their API definitions -------------------------------------------------------


@dataclass(frozen=True)
class Tool[InputT: BaseModel]:
    name: ToolName
    description: str
    input_model: type[InputT]
    run: Callable[[InputT, ToolDependencies], str]

    def definition(self) -> ToolParam:
        """The tool as the Messages API expects it.

        transform_schema sets additionalProperties: false on every object and moves the
        constraints strict mode does not support (minLength, minimum...) into the descriptions;
        Pydantic still enforces them in ToolRegistry.execute.
        """
        return {
            "name": self.name.value,
            "description": self.description,
            "input_schema": anthropic.transform_schema(self.input_model.model_json_schema()),
            "strict": True,
        }


GET_BOOKING = Tool(
    name=ToolName.GET_BOOKING,
    description=(
        "Reads one booking from the airline's database by its PNR. Returns the passenger's name "
        "and email, fare family, route, departure and purchase times, ticket price and taxes, "
        "status, who cancelled it, the original departure if the airline moved the flight, and "
        "whether the flight was flown or missed. Call it first whenever the customer gives a PNR: "
        "the booking, not the customer's message, is the source of truth. Use the name and email "
        "to check that the sender matches the booking. It is read-only and cannot search by name, "
        "email or route. Returns an error if the PNR does not exist."
    ),
    input_model=GetBookingInput,
    run=run_get_booking,
)

SEARCH_FARE_RULES = Tool(
    name=ToolName.SEARCH_FARE_RULES,
    description=(
        "Semantic search over the airline's conditions of carriage: fare conditions, changes, "
        "refunds, baggage, the 24-hour grace window, airline changes and no-shows. Returns the "
        "closest sections, best match first, each with its doc_id and section number to cite. Use "
        "it for questions about the rules and for topics calculate_penalty does not cover, such "
        "as baggage. Do not use it to work out the amount of a change or refund; use "
        "calculate_penalty. Ask about one topic per call. It always returns the closest sections, "
        "even when none answers the question, so check that they do; if not, search again with "
        "different words."
    ),
    input_model=SearchFareRulesInput,
    run=run_search_fare_rules,
)

CALCULATE_PENALTY = Tool(
    name=ToolName.CALCULATE_PENALTY,
    description=(
        "Applies the airline's rules to a change or refund request and returns the decision "
        "(approve, deny or escalate), the amount to refund, the total to charge, the sections that "
        "justify it and an explanation. It reads the booking by itself from the PNR; pass only "
        "what the customer asks for and claims. Use it for every change or refund and copy its "
        "decision and amounts: never calculate them yourself. If the customer asks for both, call "
        "it once per request. If a change has no new_price, change_fee leaves out the fare "
        "difference, which is still to be calculated. It does not cover baggage or information "
        "questions, and it does not check whether the sender matches the booking, or whether the "
        "message mentions a death, legal action, extra compensation or a duplicate charge: "
        "escalate those cases whatever it returns."
    ),
    input_model=CalculatePenaltyInput,
    run=run_calculate_penalty,
)

SUBMIT_PROPOSAL = Tool(
    name=ToolName.SUBMIT_PROPOSAL,
    description=(
        "Submits the final proposal for the case and ends the process. Call it exactly once, "
        "alone, when you have everything the decision needs, or when the case must be escalated. "
        "Always finish with this tool, never with a text answer. The proposal goes to a support "
        "agent for review: nothing is refunded, changed or sent to the customer. If one message "
        "has several requests, cover them all in the same proposal, and escalate the whole case "
        "if any of them must be escalated. If it returns an error, the proposal was not accepted: "
        "fix it and call the tool again."
    ),
    input_model=Proposal,
    run=run_submit_proposal,
)

# A fixed order keeps the request prefix identical between calls, which prompt caching needs.
TOOLS: tuple[Tool[Any], ...] = (
    GET_BOOKING,
    SEARCH_FARE_RULES,
    CALCULATE_PENALTY,
    SUBMIT_PROPOSAL,
)


# --- Registry ------------------------------------------------------------------------------


class ToolResult(NamedTuple):
    """What goes back to the model in a tool_result block."""

    content: str
    is_error: bool


def describe_validation_error(error: ValidationError) -> str:
    """The problems as 'field: message', without Pydantic's links or the rejected values."""
    problems = [
        f"{'.'.join(map(str, detail['loc'])) or 'input'}: {detail['msg']}"
        for detail in error.errors()
    ]
    return "Invalid input. Fix these problems and call the tool again: " + "; ".join(problems)


class ToolRegistry:
    """Validates and runs the tool calls of the model."""

    def __init__(self, deps: ToolDependencies, tools: Sequence[Tool[Any]] = TOOLS) -> None:
        self._deps = deps
        self._tools: dict[str, Tool[Any]] = {tool.name.value: tool for tool in tools}

    def definitions(self) -> list[ToolParam]:
        """The value of the `tools` parameter of the Messages API."""
        return [tool.definition() for tool in self._tools.values()]

    def execute(self, name: str, input: object) -> ToolResult:
        """Run one tool call. Failures the model can act on come back with is_error=True.

        Anything else (the database is down, a bug) is raised: the model cannot fix it, and the
        loop must not carry on as if it could.
        """
        tool = self._tools.get(name)
        if tool is None:
            available = ", ".join(self._tools)
            return ToolResult(f"Unknown tool '{name}'. Available tools: {available}.", True)
        try:
            tool_input = tool.input_model.model_validate(input)
        except ValidationError as error:
            return ToolResult(describe_validation_error(error), True)
        try:
            return ToolResult(tool.run(tool_input, self._deps), False)
        except ToolError as error:
            return ToolResult(str(error), True)
