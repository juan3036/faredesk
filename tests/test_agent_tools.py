"""The tool registry with fake dependencies: no API, no database and no embedding model."""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from anthropic.types import ToolParam

from booking_data import booking_data
from faredesk.agent.tools import (
    Proposal,
    ToolDependencies,
    ToolRegistry,
    ToolResult,
    ToolServerError,
    parse_booking,
    read_booking,
)
from faredesk.booking import Booking, FareFamily
from faredesk.rag.search import RetrievedChunk
from faredesk.reference import REFERENCE_NOW
from mcp_server.server import BookingDetails

BOOKING = Booking.model_validate(booking_data())
CHUNK = RetrievedChunk(
    doc_id="fare_classic",
    section_number="4.2",
    heading="Refund",
    content="Refunds are allowed.",
    context_prefix="Classic Fare > 4.2 Refund",
    score=0.8,
)


class FakeRemote:
    """Stands in for the MCP server: knows one booking and answers in the server's format."""

    def definitions(self) -> list[ToolParam]:
        return [
            {
                "name": "get_booking",
                "description": "Reads a booking.",
                "input_schema": {"type": "object", "properties": {"pnr": {"type": "string"}}},
            }
        ]

    def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        assert name == "get_booking"
        if arguments["pnr"] != BOOKING.pnr:
            return ToolResult(f"No booking exists with PNR {arguments['pnr']}.", True)
        return ToolResult(BookingDetails.from_booking(BOOKING).model_dump_json(), False)


def make_registry(
    chunks: list[RetrievedChunk] | None = None,
    searches: list[tuple[str, FareFamily | None]] | None = None,
) -> ToolRegistry:
    """A registry that knows one booking and records the searches it receives."""

    def search(question: str, family: FareFamily | None) -> list[RetrievedChunk]:
        if searches is not None:
            searches.append((question, family))
        return [CHUNK] if chunks is None else chunks

    remote = FakeRemote()
    return ToolRegistry(
        ToolDependencies(
            find_booking=lambda pnr: read_booking(remote, pnr),
            search_rules=search,
            now=REFERENCE_NOW,
        ),
        remote,
    )


def proposal_input(**changes: Any) -> dict[str, Any]:  # noqa: ANN401  # any field, any type
    data: dict[str, Any] = {
        "decision": "approve",
        "refund_amount": 170.1,
        "change_fee": 0,
        "currency": "USD",
        "rule_citations": [{"doc_id": "fare_classic", "section": "4.2"}],
        "customer_reply": "Hola Ana, su reembolso fue aprobado.",
        "internal_notes": "Classic, 10 days before departure.",
        "confidence": "high",
    }
    return data | changes


def nodes(schema: object) -> Iterator[dict[str, Any]]:
    """Every dict inside a JSON schema, itself included."""
    if isinstance(schema, dict):
        yield schema
        for value in schema.values():
            yield from nodes(value)
    elif isinstance(schema, list):
        for item in schema:
            yield from nodes(item)


# --- Definitions ---------------------------------------------------------------------------


def test_definitions_list_the_four_tools_and_the_local_ones_are_strict() -> None:
    definitions = make_registry().definitions()

    assert [d["name"] for d in definitions] == [
        "get_booking",
        "search_fare_rules",
        "calculate_penalty",
        "submit_proposal",
    ]
    for definition in definitions[1:]:
        assert definition.get("strict") is True
        assert definition.get("description")
    json.dumps(definitions)  # must be serializable as is


def test_local_schemas_close_every_object_and_use_only_supported_keywords() -> None:
    unsupported = {"default", "minimum", "exclusiveMinimum", "minLength", "maxLength", "pattern"}
    for definition in make_registry().definitions()[1:]:
        for node in nodes(definition["input_schema"]):
            assert not unsupported & node.keys()
            if node.get("type") == "object":
                assert node["additionalProperties"] is False


def test_proposal_schema_requires_every_field() -> None:
    schema: Any = make_registry().definitions()[3]["input_schema"]

    assert set(schema["required"]) == set(Proposal.model_fields)


# --- Execution -----------------------------------------------------------------------------


def test_get_booking_runs_in_the_server_and_its_result_can_be_parsed() -> None:
    content, is_error = make_registry().execute("get_booking", {"pnr": "ABC234"})

    assert not is_error
    masked = BOOKING.model_copy(update={"email": "a***@example.com"})
    assert parse_booking(content) == masked


def test_get_booking_rejects_an_input_that_is_not_an_object() -> None:
    assert make_registry().execute("get_booking", "ABC234").is_error


def test_calculate_penalty_normalizes_the_pnr() -> None:
    tool_input = {"pnr": " abc234 ", "request_type": "refund"}

    assert not make_registry().execute("calculate_penalty", tool_input).is_error


@pytest.mark.parametrize(
    ("name", "tool_input"),
    [
        ("get_booking", {"pnr": "ZZZ999"}),
        ("calculate_penalty", {"pnr": "ZZZ999", "request_type": "refund"}),
    ],
)
def test_missing_pnr_is_an_error_result(name: str, tool_input: dict[str, Any]) -> None:
    content, is_error = make_registry().execute(name, tool_input)

    assert is_error
    assert "ZZZ999" in content


def test_search_passes_the_filters_and_returns_citable_sections() -> None:
    searches: list[tuple[str, FareFamily | None]] = []

    content, is_error = make_registry(searches=searches).execute(
        "search_fare_rules", {"question": "Can I get a refund?", "fare_family": "Classic"}
    )

    assert not is_error
    assert searches == [("Can I get a refund?", FareFamily.CLASSIC)]
    assert 'doc_id="fare_classic" section="4.2"' in content
    assert "Refunds are allowed." in content


def test_search_without_results_is_an_error_result() -> None:
    result = make_registry(chunks=[]).execute(
        "search_fare_rules", {"question": "Pets?", "fare_family": None}
    )

    assert result.is_error
    assert "no rules" in result.content


def test_calculate_penalty_returns_amounts_and_citations() -> None:
    content, is_error = make_registry().execute(
        "calculate_penalty", {"pnr": "ABC234", "request_type": "refund"}
    )

    assert not is_error
    result = json.loads(content)
    assert result["decision"] == "approve"
    assert result["refund_amount"] == "170.00"  # 40 + 50% of 260
    assert result["rule_citations"] == [{"doc_id": "fare_classic", "section": "4.2"}]


def test_calculate_penalty_passes_the_change_price() -> None:
    content, _ = make_registry().execute(
        "calculate_penalty", {"pnr": "ABC234", "request_type": "change", "new_price": 350.1}
    )

    assert json.loads(content)["change_fee"] == "125.10"  # 75 + (350.10 - 300)


@pytest.mark.parametrize(
    "claim",
    [
        {"airline_cancelled": True},
        {"schedule_change_hours": 5},
        {"medical_reason": True},
        {"no_show": True},
    ],
)
def test_calculate_penalty_passes_the_claims(claim: dict[str, Any]) -> None:
    content, is_error = make_registry().execute(
        "calculate_penalty", {"pnr": "ABC234", "request_type": "refund"} | claim
    )

    assert not is_error
    assert json.loads(content)["decision"] == "escalate"


def test_calculate_penalty_rejects_a_price_on_a_refund() -> None:
    content, is_error = make_registry().execute(
        "calculate_penalty", {"pnr": "ABC234", "request_type": "refund", "new_price": 100}
    )

    assert is_error
    assert "only to a change" in content


def test_submit_proposal_accepts_a_valid_proposal() -> None:
    assert make_registry().execute("submit_proposal", proposal_input()) == (
        "Proposal submitted.",
        False,
    )


def test_submit_proposal_accepts_an_escalation_without_amounts_or_citations() -> None:
    result = make_registry().execute(
        "submit_proposal",
        proposal_input(decision="escalate", refund_amount=None, change_fee=None, rule_citations=[]),
    )

    assert not result.is_error


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"decision": "escalate"}, "must be null to escalate"),
        ({"refund_amount": None}, "are required to approve or deny"),
        ({"rule_citations": []}, "at least one section"),
        ({"refund_amount": -1}, "refund_amount"),
        ({"currency": "EUR"}, "currency"),
        ({"confidence": "certain"}, "confidence"),
        ({"rule_citations": [{"doc_id": "fare_classic"}]}, "rule_citations.0.section"),
    ],
)
def test_submit_proposal_rejects_an_invalid_proposal(changes: dict[str, Any], message: str) -> None:
    content, is_error = make_registry().execute("submit_proposal", proposal_input(**changes))

    assert is_error
    assert message in content


@pytest.mark.parametrize(
    ("tool_input", "field"),
    [
        ({"request_type": "refund"}, "pnr"),
        ({"pnr": "ABC", "request_type": "refund"}, "pnr"),
        ({"pnr": "ABC234", "request_type": "refund", "x": 1}, "x"),
        ("ABC234", "input"),
    ],
)
def test_invalid_input_is_an_error_that_names_the_field(tool_input: object, field: str) -> None:
    content, is_error = make_registry().execute("calculate_penalty", tool_input)

    assert is_error
    assert f"{field}: " in content
    assert "pydantic.dev" not in content


def test_unknown_tool_is_an_error_that_lists_the_tools() -> None:
    content, is_error = make_registry().execute("cancel_booking", {})

    assert is_error
    assert "get_booking" in content
    assert "submit_proposal" in content


def test_unexpected_failures_are_raised() -> None:
    class BrokenRemote(FakeRemote):
        def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
            raise ToolServerError("connection closed")

    remote = BrokenRemote()
    registry = ToolRegistry(
        ToolDependencies(
            find_booking=lambda pnr: read_booking(remote, pnr),
            search_rules=lambda question, family: [],
            now=REFERENCE_NOW,
        ),
        remote,
    )

    for name in ("get_booking", "calculate_penalty"):
        with pytest.raises(ToolServerError):
            registry.execute(name, {"pnr": "ABC234", "request_type": "refund"})
