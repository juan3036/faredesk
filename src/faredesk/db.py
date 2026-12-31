import psycopg
from psycopg import sql
from psycopg.rows import class_row
from pydantic import BaseModel, SecretStr

from faredesk.booking import Booking
from faredesk.config import Settings

CONNECT_TIMEOUT_SECONDS = 5


class DatabaseStatus(BaseModel):
    """Result of the database health check."""

    server_version: str
    has_vector: bool


def connect(database_url: SecretStr, *, autocommit: bool = False) -> psycopg.Connection:
    """Open a new connection to the given database."""
    return psycopg.connect(
        database_url.get_secret_value(),
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
        autocommit=autocommit,
    )


def get_connection(*, autocommit: bool = False) -> psycopg.Connection:
    """Open a new connection to the database configured in DATABASE_URL."""
    settings = Settings()  # pyright: ignore[reportCallIssue]  # values come from the environment
    return connect(settings.database_url, autocommit=autocommit)


def check_database(connection: psycopg.Connection) -> DatabaseStatus:
    """Read the server version and whether the vector extension is installed."""
    query = """
        SELECT current_setting('server_version') AS server_version,
               EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') AS has_vector
    """
    with connection.cursor(row_factory=class_row(DatabaseStatus)) as cursor:
        status = cursor.execute(query).fetchone()
    if status is None:
        raise RuntimeError("The database status query returned no rows.")
    return status


def fetch_booking(connection: psycopg.Connection, pnr: str) -> Booking | None:
    """Read one booking by its PNR, or None if it does not exist."""
    query = sql.SQL("SELECT {columns} FROM bookings WHERE pnr = %(pnr)s").format(
        columns=sql.SQL(", ").join(map(sql.Identifier, Booking.model_fields))
    )
    with connection.cursor(row_factory=class_row(Booking)) as cursor:
        return cursor.execute(query, {"pnr": pnr}).fetchone()


def fetch_bookings_by_email(
    connection: psycopg.Connection, email: str, limit: int
) -> list[Booking]:
    """Read up to limit bookings of one email, ignoring case, earliest departure first."""
    query = sql.SQL(
        "SELECT {columns} FROM bookings WHERE lower(email) = lower(%(email)s) "
        "ORDER BY departure_at, pnr LIMIT %(limit)s"
    ).format(columns=sql.SQL(", ").join(map(sql.Identifier, Booking.model_fields)))
    with connection.cursor(row_factory=class_row(Booking)) as cursor:
        return cursor.execute(query, {"email": email, "limit": limit}).fetchall()
