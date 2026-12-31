"""The MCP adapter: against the server in this process, and over stdio as an integration test."""

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from mcp import StdioServerParameters
from mcp.types import Tool

from booking_data import booking_data
from faredesk.agent.mcp_tools import (
    SERVER_PATH,
    connect_mcp,
    server_target,
    stdio_server,
    to_definition,
)
from faredesk.agent.tools import ToolServerError, parse_booking
from faredesk.booking import Booking
from faredesk.config import Settings
from mcp_server import server

BOOKING = Booking.model_validate(booking_data())


@pytest.fixture
def one_booking(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the database of the server with one booking."""

    @contextmanager
    def fake_connection() -> Iterator[None]:
        yield None

    def fake_fetch(connection: object, pnr: str) -> Booking | None:
        return BOOKING if pnr == BOOKING.pnr else None

    monkeypatch.setattr(server, "readonly_connection", fake_connection)
    monkeypatch.setattr(server, "fetch_booking", fake_fetch)


def make_settings(url: str | None) -> Settings:
    values = {"anthropic_api_key": "unused", "database_url": "unused", "mcp_server_url": url}
    return Settings.model_validate(values)


def test_to_definition_has_only_what_the_api_needs() -> None:
    schema = {"type": "object", "properties": {"pnr": {"type": "string"}}, "required": ["pnr"]}

    definition = to_definition(Tool(name="get_booking", description="Reads.", input_schema=schema))

    assert definition == {"name": "get_booking", "description": "Reads.", "input_schema": schema}


def test_only_the_allowed_tools_are_offered() -> None:
    with connect_mcp(server.mcp) as every, connect_mcp(server.mcp, ["get_booking"]) as limited:
        assert [d["name"] for d in every.definitions()] == ["get_booking", "list_bookings_by_email"]
        assert [d["name"] for d in limited.definitions()] == ["get_booking"]


def test_a_missing_tool_is_reported_when_connecting() -> None:
    with (
        pytest.raises(ToolServerError, match="cancel_booking"),
        connect_mcp(server.mcp, ["cancel_booking"]),
    ):
        pass


def test_call_tool_returns_the_content(one_booking: None) -> None:
    with connect_mcp(server.mcp) as tools:
        content, is_error = tools.call_tool("get_booking", {"pnr": " abc234 "})

    assert not is_error
    booking = parse_booking(content)
    assert booking == BOOKING.model_copy(update={"email": "a***@example.com"})


@pytest.mark.parametrize("pnr", ["ZZZ999", "ABC"])
def test_an_error_of_the_tool_is_a_result(one_booking: None, pnr: str) -> None:
    with connect_mcp(server.mcp) as tools:
        content, is_error = tools.call_tool("get_booking", {"pnr": pnr})

    assert is_error
    assert content


def test_errors_of_the_caller_are_not_wrapped() -> None:
    with pytest.raises(KeyError), connect_mcp(server.mcp):
        raise KeyError("caller")


@pytest.mark.parametrize(
    "target",
    [StdioServerParameters(command="/missing/python"), "http://127.0.0.1:1/mcp"],
    ids=["stdio", "url"],
)
def test_an_unreachable_server_is_a_tool_server_error(target: StdioServerParameters | str) -> None:
    with pytest.raises(ToolServerError, match="Could not connect"), connect_mcp(target):
        pass


def test_the_target_is_the_url_only_when_it_is_set() -> None:
    assert server_target(make_settings("http://localhost:8000/mcp")) == "http://localhost:8000/mcp"

    target = server_target(make_settings(None))
    assert isinstance(target, StdioServerParameters)
    assert target.args == [str(SERVER_PATH)]


def test_the_subprocess_gets_only_its_own_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    monkeypatch.setenv("MCP_DATABASE_URL", "postgresql://readonly")

    assert stdio_server().env == {"MCP_DATABASE_URL": "postgresql://readonly"}


@pytest.mark.integration
def test_stdio_server_lists_its_tools_and_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Launches the real server. It needs no database: the invalid PNR is rejected before it."""
    monkeypatch.setenv("MCP_DATABASE_URL", "postgresql://unused")
    with connect_mcp(stdio_server()) as tools:
        definitions = {definition["name"]: definition for definition in tools.definitions()}
        invalid = tools.call_tool("get_booking", {"pnr": "ABC"})

    assert set(definitions) == {"get_booking", "list_bookings_by_email"}
    assert definitions["get_booking"].get("description")
    assert definitions["get_booking"]["input_schema"].get("required") == ["pnr"]
    assert invalid.is_error
