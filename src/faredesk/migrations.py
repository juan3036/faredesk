"""Apply the SQL files in db/migrations/ in order and record them in schema_migrations."""

import re
from pathlib import Path
from typing import LiteralString, cast

import psycopg
from pydantic import BaseModel, ConfigDict

# db/ lives at the repository root, outside the package, like prompts/ and evals/.
MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "db" / "migrations"

# For example 002_fare_rule_chunks.sql: a three-digit version, then a snake_case name.
FILE_NAME_PATTERN = re.compile(r"^(\d{3})_([a-z0-9_]+)\.sql$")

CREATE_MIGRATIONS_TABLE = """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version    integer     PRIMARY KEY,
        name       text        NOT NULL,
        applied_at timestamptz NOT NULL DEFAULT now()
    )
"""


class MigrationError(Exception):
    """The migrations folder holds a file that cannot be applied safely."""


class Migration(BaseModel):
    """One SQL file of db/migrations/."""

    model_config = ConfigDict(frozen=True)

    version: int
    name: str
    path: Path


def parse_migration(path: Path) -> Migration:
    """Read the version and the name from a migration file name."""
    match = FILE_NAME_PATTERN.match(path.name)
    if match is None:
        raise MigrationError(
            f"Invalid migration file name: {path.name}. Expected NNN_snake_case_name.sql."
        )
    return Migration(version=int(match.group(1)), name=match.group(2), path=path)


def discover_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """List the migrations of a folder, sorted by version."""
    if not directory.is_dir():
        raise MigrationError(f"Migrations folder not found: {directory}")
    migrations = sorted(
        (parse_migration(path) for path in directory.glob("*.sql")),
        key=lambda migration: migration.version,
    )
    for previous, current in zip(migrations, migrations[1:], strict=False):
        if previous.version == current.version:
            raise MigrationError(
                f"Two migrations share version {current.version:03d}: "
                f"{previous.path.name} and {current.path.name}"
            )
    return migrations


def pending_migrations(migrations: list[Migration], applied: set[int]) -> list[Migration]:
    """Return the migrations whose version is not applied yet, keeping their order."""
    return [migration for migration in migrations if migration.version not in applied]


def ensure_migrations_table(connection: psycopg.Connection) -> None:
    """Create schema_migrations if it does not exist."""
    with connection.transaction():
        connection.execute(CREATE_MIGRATIONS_TABLE)


def applied_versions(connection: psycopg.Connection) -> set[int]:
    """Read the versions already recorded in schema_migrations."""
    rows = connection.execute("SELECT version FROM schema_migrations").fetchall()
    return {row[0] for row in rows}


def apply_migration(connection: psycopg.Connection, migration: Migration) -> None:
    """Run one migration file and record it, in a single transaction.

    If any statement fails, the whole file is rolled back and nothing is recorded.
    """
    # The files are part of the repository, so they are trusted like a literal query.
    sql = cast(LiteralString, migration.path.read_text(encoding="utf-8"))
    with connection.transaction():
        # Without parameters, psycopg sends the file as one query, so it may hold
        # several statements.
        connection.execute(sql)
        connection.execute(
            "INSERT INTO schema_migrations (version, name) VALUES (%s, %s)",
            (migration.version, migration.name),
        )


def migrate(connection: psycopg.Connection, migrations: list[Migration]) -> list[Migration]:
    """Apply the pending migrations in order and return the ones applied.

    The connection must be in autocommit mode, so that each migration commits on its own.
    """
    ensure_migrations_table(connection)
    pending = pending_migrations(migrations, applied_versions(connection))
    for migration in pending:
        apply_migration(connection, migration)
    return pending
