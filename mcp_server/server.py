"""MCP server "andes-bookings": read-only access to the bookings and the fare rules.

Run it with `uv run python mcp_server/server.py`. By default it speaks MCP over stdio, so stdout
belongs to the protocol: anything else written there corrupts the session. Log to stderr and
never print. With `--transport streamable-http` it listens on http://HOST:PORT/mcp instead,
without authentication: for local development only.

The docstrings of the tools and the resource are sent to the client as their descriptions. They
are prompt text, written for the model.
"""

import argparse
import logging
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from decimal import Decimal
from typing import Annotated, Literal, Self

import psycopg
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError, ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from faredesk.booking import Booking, BookingStatus, CancelledBy, FareFamily, TravelOutcome
from faredesk.config import McpSettings
from faredesk.db import connect, fetch_booking, fetch_bookings_by_email
from faredesk.rag.ingest import FARE_RULES_DIR

logger = logging.getLogger("andes_bookings")

# --- Inputs --------------------------------------------------------------------------------

# The pattern is published in the JSON Schema and enforced by the server before the tool runs.
# It accepts lowercase because Pydantic checks it before to_upper is applied.
Pnr = Annotated[
    str,
    StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z0-9]{6}$"),
    Field(description="Booking reference: exactly 6 letters or digits, for example ABC234."),
]
# A shape check, not full RFC 5322: the email is only compared with the ones in the database.
# Control characters are excluded because Postgres rejects NUL, which would look like an outage.
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        max_length=254,
        pattern=(r"^[^@\s\x00-\x1f\x7f]+@[^@\s.\x00-\x1f\x7f]+(\.[^@\s.\x00-\x1f\x7f]+)+$"),
    ),
    Field(description="Full email address of the passenger, for example ana@example.com."),
]

# --- Outputs -------------------------------------------------------------------------------


def mask_email(email: str) -> str:
    """Keep the first character and the domain: ana@example.com becomes a***@example.com."""
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}"


class BookingDetails(BaseModel):
    """A booking as the client sees it. It has no field for the full email."""

    pnr: str
    passenger_name: str
    email_masked: str = Field(description="Partly hidden email, for example a***@example.com.")
    fare_family: FareFamily
    origin: str = Field(description="IATA code of the departure airport.")
    destination: str = Field(description="IATA code of the arrival airport.")
    departure_at: AwareDatetime
    ticket_price: Decimal = Field(description="Total paid, taxes included.")
    taxes_amount: Decimal = Field(description="Part of ticket_price that is taxes and fees.")
    currency: str
    status: BookingStatus
    booked_at: AwareDatetime
    cancelled_by: CancelledBy | None = Field(description="Set only if status is cancelled.")
    airline_original_departure_at: AwareDatetime | None = Field(
        description="Departure before the airline moved the flight; null if it did not move it."
    )
    travel_outcome: TravelOutcome | None = Field(
        description="Whether the flight was flown or missed; null if it has not departed."
    )

    @classmethod
    def from_booking(cls, booking: Booking) -> Self:
        return cls(
            email_masked=mask_email(booking.email),
            **booking.model_dump(exclude={"email"}),
        )


class BookingSummary(BaseModel):
    pnr: str
    route: str = Field(description="Origin and destination IATA codes, for example BOG-LIM.")
    departure_at: AwareDatetime
    status: BookingStatus

    @classmethod
    def from_booking(cls, booking: Booking) -> Self:
        return cls(
            pnr=booking.pnr,
            route=f"{booking.origin}-{booking.destination}",
            departure_at=booking.departure_at,
            status=booking.status,
        )


class BookingList(BaseModel):
    """An object, not a bare list, so that "no bookings" is explicit instead of empty content."""

    bookings: list[BookingSummary]
    truncated: bool = Field(description="True if the passenger has more bookings than the listed.")


# The most bookings that one call to list_bookings_by_email returns.
MAX_LISTED_BOOKINGS = 50

# --- Server --------------------------------------------------------------------------------

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

# log_level=None: the SDK leaves logging alone and configure_logging() decides.
mcp = MCPServer(
    "andes-bookings",
    instructions=(
        "Read-only access to the bookings and fare rules of Andes Air. It cannot change, cancel "
        "or refund a booking."
    ),
    log_level=None,
)


@contextmanager
def readonly_connection() -> Iterator[psycopg.Connection]:
    """Open a connection as the SELECT-only user.

    The cause of a database error goes to the log; the model only learns that it cannot fix it.
    """
    settings = McpSettings()  # pyright: ignore[reportCallIssue]  # values come from the environment
    try:
        with connect(settings.mcp_database_url) as connection:
            yield connection
    except psycopg.Error as error:
        logger.exception("Database error")
        raise ToolError(
            "The bookings database is not available. Changing the arguments will not help."
        ) from error


@mcp.tool(annotations=READ_ONLY)
def get_booking(pnr: Pnr) -> BookingDetails:
    """Read one Andes Air booking by its PNR (booking reference).

    Returns the passenger's name, fare family, route, departure and purchase times, ticket price
    and taxes, status, who cancelled it, the original departure if the airline moved the flight,
    and whether the flight was flown or missed. The email is partly hidden (a***@example.com);
    the full address is not available. Use it when you know the PNR; if you only have the
    passenger's email, call list_bookings_by_email first. Returns an error if no booking has that
    PNR: ask for the right one, do not guess.
    """
    with readonly_connection() as connection:
        booking = fetch_booking(connection, pnr)
    if booking is None:
        raise ToolError(f"No booking exists with PNR {pnr}. Check it with the user; do not guess.")
    return BookingDetails.from_booking(booking)


@mcp.tool(annotations=READ_ONLY)
def list_bookings_by_email(email: Email) -> BookingList:
    """List the Andes Air bookings of one passenger, by email address.

    Returns the PNR, route, departure time and status of each booking, earliest departure first.
    The email must be complete and is matched exactly, ignoring case: partial or masked addresses
    find nothing. An empty list means that no booking has that email. If truncated is true, the
    passenger has more bookings than the ones listed. Call get_booking with a PNR from the list
    to read the fare, the price and the other details.
    """
    with readonly_connection() as connection:
        # One more than the maximum, to know if any booking is left out.
        found = fetch_bookings_by_email(connection, email, MAX_LISTED_BOOKINGS + 1)
    bookings = found[:MAX_LISTED_BOOKINGS]
    # The email is personal data, so only the count is logged.
    logger.info("list_bookings_by_email found %d booking(s)", len(bookings))
    return BookingList(
        bookings=[BookingSummary.from_booking(booking) for booking in bookings],
        truncated=len(found) > MAX_LISTED_BOOKINGS,
    )


@mcp.resource("fare-rules://{doc_id}", mime_type="text/markdown")
def fare_rules(doc_id: str) -> str:
    """One document of Andes Air's conditions of carriage, complete, in markdown.

    doc_id is one of: fare_basic, fare_classic, fare_flex (the rules of each fare family),
    special_after_departure, special_airline_changes, special_baggage, special_grace_window
    (rules for every fare).
    """
    # doc_id is looked up among the existing files and never used to build a path.
    paths = {path.stem: path for path in FARE_RULES_DIR.glob("*.md")}
    if doc_id not in paths:
        raise ResourceNotFoundError(
            f"No fare rules document '{doc_id}'. Available: {', '.join(sorted(paths))}."
        )
    return paths[doc_id].read_text(encoding="utf-8")


# --- Command line --------------------------------------------------------------------------

# Without authentication, a website could reach the server through the user's browser (DNS
# rebinding). The SDK checks these headers by itself only when the host is localhost, and in the
# container it is 0.0.0.0.
LOCAL_CLIENTS_ONLY = TransportSecuritySettings(
    allowed_hosts=["localhost:*", "127.0.0.1:*"],
    allowed_origins=["http://localhost:*", "http://127.0.0.1:*"],
)


class ServerOptions(BaseModel):
    """The command-line arguments. host and port are only used by streamable-http."""

    model_config = ConfigDict(frozen=True)

    transport: Literal["stdio", "streamable-http"]
    host: str
    port: int = Field(ge=1, le=65535)


def parse_options(arguments: Sequence[str] | None = None) -> ServerOptions:
    """Read the options from arguments, or from the command line if it is None."""
    parser = argparse.ArgumentParser(description="MCP server with read-only access to bookings.")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    return ServerOptions.model_validate(vars(parser.parse_args(arguments)))


def run_server(options: ServerOptions) -> None:
    """Serve until the client disconnects (stdio) or the process is stopped (streamable-http)."""
    if options.transport == "stdio":
        mcp.run()
    else:
        mcp.run(
            "streamable-http",
            host=options.host,
            port=options.port,
            transport_security=LOCAL_CLIENTS_ONLY,
        )


def configure_logging() -> None:
    """Send every log record to stderr."""
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def main(arguments: Sequence[str] | None = None) -> None:
    """Start the server, or fail at once if its settings are missing."""
    configure_logging()
    options = parse_options(arguments)
    McpSettings()  # pyright: ignore[reportCallIssue]  # values come from the environment
    run_server(options)


if __name__ == "__main__":
    main()
