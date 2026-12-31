import asyncio
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import psycopg
import pytest
from mcp import Client, MCPError
from mcp.types import CallToolResult, ListToolsResult, TextContent, TextResourceContents
from pydantic import SecretStr, ValidationError
from pydantic_settings import BaseSettings
from starlette.testclient import TestClient

from booking_data import booking_data
from faredesk.booking import Booking
from faredesk.config import McpSettings, Settings
from faredesk.rag.ingest import FARE_RULES_DIR
from mcp_server import server

BOOKING = Booking.model_validate(booking_data())


@pytest.fixture
def lookups(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the database with one booking and record the values it is asked for."""
    seen: list[str] = []

    @contextmanager
    def fake_connection() -> Iterator[None]:
        yield None

    def fake_fetch_booking(connection: object, pnr: str) -> Booking | None:
        seen.append(pnr)
        return BOOKING if pnr == BOOKING.pnr else None

    def fake_fetch_by_email(connection: object, email: str, limit: int) -> list[Booking]:
        seen.append(email)
        return [BOOKING] if email == BOOKING.email else []

    monkeypatch.setattr(server, "readonly_connection", fake_connection)
    monkeypatch.setattr(server, "fetch_booking", fake_fetch_booking)
    monkeypatch.setattr(server, "fetch_bookings_by_email", fake_fetch_by_email)
    return seen


def call(name: str, **arguments: Any) -> CallToolResult:  # noqa: ANN401  # any JSON value
    async def run() -> CallToolResult:
        async with Client(server.mcp) as client:
            return await client.call_tool(name, arguments)

    return asyncio.run(run())


def list_tools() -> ListToolsResult:
    async def run() -> ListToolsResult:
        async with Client(server.mcp) as client:
            return await client.list_tools()

    return asyncio.run(run())


def read(uri: str) -> TextResourceContents:
    async def run() -> TextResourceContents:
        async with Client(server.mcp) as client:
            result = await client.read_resource(uri)
            return cast(TextResourceContents, result.contents[0])

    return asyncio.run(run())


def text(result: CallToolResult) -> str:
    return "\n".join(block.text for block in result.content if isinstance(block, TextContent))


@pytest.mark.parametrize(
    ("email", "masked"),
    [("ana@example.com", "a***@example.com"), ("a@example.com", "a***@example.com")],
)
def test_mask_email(email: str, masked: str) -> None:
    assert server.mask_email(email) == masked


def test_get_booking_never_returns_the_full_email(lookups: list[str]) -> None:
    result = call("get_booking", pnr="ABC234")

    assert not result.is_error
    assert result.structured_content is not None
    assert result.structured_content["email_masked"] == "a***@example.com"
    assert result.structured_content["ticket_price"] == "300.00"
    assert BOOKING.email not in result.model_dump_json()


def test_get_booking_normalizes_the_pnr(lookups: list[str]) -> None:
    assert not call("get_booking", pnr=" abc234 ").is_error
    assert lookups == ["ABC234"]


@pytest.mark.parametrize("pnr", ["", "ABC23", "ABC2345", "ABC-23", "ÁBC234", "ABC234\nX"])
def test_get_booking_rejects_an_invalid_pnr(lookups: list[str], pnr: str) -> None:
    assert call("get_booking", pnr=pnr).is_error
    assert lookups == []


def test_get_booking_reports_an_unknown_pnr(lookups: list[str]) -> None:
    result = call("get_booking", pnr="ZZZ999")

    assert result.is_error
    assert "No booking exists with PNR ZZZ999" in text(result)


def test_list_bookings_by_email_returns_only_the_summary(lookups: list[str]) -> None:
    result = call("list_bookings_by_email", email=BOOKING.email)

    assert result.structured_content is not None
    [summary] = result.structured_content["bookings"]
    assert set(summary) == {"pnr", "route", "departure_at", "status"}
    assert summary["route"] == "BOG-LIM"


def test_list_bookings_by_email_is_explicit_when_empty(lookups: list[str]) -> None:
    result = call("list_bookings_by_email", email="nobody@example.com")

    assert not result.is_error
    assert result.structured_content == {"bookings": [], "truncated": False}
    assert "bookings" in text(result)


@pytest.mark.parametrize(
    ("stored", "truncated"),
    [(server.MAX_LISTED_BOOKINGS, False), (server.MAX_LISTED_BOOKINGS + 5, True)],
    ids=["at-the-limit", "over-the-limit"],
)
def test_list_bookings_by_email_says_when_it_is_truncated(
    lookups: list[str], monkeypatch: pytest.MonkeyPatch, stored: int, truncated: bool
) -> None:
    def fetch(connection: object, email: str, limit: int) -> list[Booking]:
        return [BOOKING] * min(stored, limit)

    monkeypatch.setattr(server, "fetch_bookings_by_email", fetch)
    result = call("list_bookings_by_email", email=BOOKING.email)

    assert result.structured_content is not None
    assert len(result.structured_content["bookings"]) == server.MAX_LISTED_BOOKINGS
    assert result.structured_content["truncated"] is truncated


@pytest.mark.parametrize(
    "email",
    [
        "",
        "ana",
        "ana@",
        "@example.com",
        "ana@example",
        "a b@c.com",
        "a\x00b@example.com",
        "ana@exa\x00mple.com",
        "ana@example.c\x7fom",
    ],
)
def test_list_bookings_by_email_rejects_an_invalid_email(lookups: list[str], email: str) -> None:
    assert call("list_bookings_by_email", email=email).is_error
    assert lookups == []


def test_database_error_is_logged_but_not_shown_to_the_model(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(database_url: SecretStr) -> psycopg.Connection:
        raise psycopg.OperationalError("secret-host refused the connection")

    monkeypatch.setenv("MCP_DATABASE_URL", "postgresql://unused")
    monkeypatch.setattr(server, "connect", fail)

    with caplog.at_level(logging.ERROR):
        result = call("get_booking", pnr="ABC234")

    assert result.is_error
    assert "not available" in text(result)
    assert "secret-host" not in text(result)
    assert "secret-host" in caplog.text


def test_input_schemas_come_from_the_type_hints() -> None:
    tools = {tool.name: tool for tool in list_tools().tools}

    assert set(tools) == {"get_booking", "list_bookings_by_email"}
    schema = tools["get_booking"].input_schema
    assert schema["required"] == ["pnr"]
    assert schema["properties"]["pnr"]["type"] == "string"
    assert schema["properties"]["pnr"]["pattern"] == "^[A-Za-z0-9]{6}$"
    for tool in tools.values():
        assert tool.description
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True


@pytest.mark.parametrize("path", sorted(FARE_RULES_DIR.glob("*.md")), ids=lambda path: path.stem)
def test_fare_rules_returns_and_describes_every_document(path: Path) -> None:
    contents = read(f"fare-rules://{path.stem}")

    assert contents.text == path.read_text(encoding="utf-8")
    assert contents.mime_type == "text/markdown"
    assert path.stem in (server.fare_rules.__doc__ or "")


@pytest.mark.parametrize("doc_id", ["missing", "..%2F..%2FREADME", "%2Fetc%2Fpasswd"])
def test_fare_rules_rejects_unknown_documents(doc_id: str) -> None:
    async def run() -> None:
        async with Client(server.mcp) as client:
            # Checked inside the session: outside, the error arrives in an ExceptionGroup.
            with pytest.raises(MCPError):
                await client.read_resource(f"fare-rules://{doc_id}")

    asyncio.run(run())


def test_settings_do_not_need_the_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("MCP_DATABASE_URL", "postgresql://readonly")

    settings = McpSettings(_env_file=None)  # pyright: ignore[reportCallIssue]

    assert settings.mcp_database_url.get_secret_value() == "postgresql://readonly"


@pytest.mark.parametrize("settings", [McpSettings, Settings])
def test_a_missing_setting_does_not_reveal_the_others(
    settings: type[BaseSettings], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("MCP_DATABASE_URL", "DATABASE_URL", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("POSTGRES_PASSWORD=hunter2\n", encoding="utf-8")

    with pytest.raises(ValidationError) as caught:
        settings(_env_file=env_file)  # pyright: ignore[reportCallIssue]

    assert "Field required" in str(caught.value)
    assert "hunter2" not in str(caught.value)


def test_main_fails_before_serving_if_the_settings_are_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    served: list[server.ServerOptions] = []
    monkeypatch.delenv("MCP_DATABASE_URL", raising=False)
    monkeypatch.setitem(McpSettings.model_config, "env_file", None)
    monkeypatch.setattr(server, "configure_logging", lambda: None)
    monkeypatch.setattr(server, "run_server", served.append)

    with pytest.raises(ValidationError):
        server.main([])
    assert served == []

    monkeypatch.setenv("MCP_DATABASE_URL", "postgresql://readonly")
    server.main([])
    assert [options.transport for options in served] == ["stdio"]


def test_the_default_transport_is_stdio() -> None:
    options = server.parse_options([])

    assert options.transport == "stdio"
    assert options.host == "127.0.0.1"


def test_an_invalid_port_is_rejected() -> None:
    with pytest.raises(ValidationError):
        server.parse_options(["--transport", "streamable-http", "--port", "70000"])


@pytest.mark.parametrize(
    ("arguments", "transport", "listens"),
    [([], None, {}), (["--transport", "streamable-http"], "streamable-http", {"port": 8000})],
    ids=["stdio", "http"],
)
def test_run_server_uses_the_transport(
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    transport: str | None,
    listens: dict[str, int],
) -> None:
    seen: list[tuple[str | None, dict[str, Any]]] = []

    def fake_run(transport: str | None = None, **options: Any) -> None:  # noqa: ANN401
        seen.append((transport, options))

    monkeypatch.setattr(server.mcp, "run", fake_run)
    server.run_server(server.parse_options(arguments))

    [(used, options)] = seen
    assert used == transport
    assert listens.items() <= options.items()
    if transport:
        assert options["transport_security"] is server.LOCAL_CLIENTS_ONLY


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Host": "localhost:8000"}, 200),
        ({"Host": "evil.example:8000"}, 421),
        ({"Host": "localhost:8000", "Origin": "http://evil.example"}, 403),
    ],
    ids=["local", "other-host", "other-origin"],
)
def test_http_only_accepts_local_clients(headers: dict[str, str], status: int) -> None:
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }
    app = server.mcp.streamable_http_app(
        host="0.0.0.0", transport_security=server.LOCAL_CLIENTS_ONLY
    )
    accept = {"Accept": "application/json, text/event-stream"}

    with TestClient(app) as client:
        response = client.post("/mcp", json=initialize, headers={**accept, **headers})

    assert response.status_code == status
