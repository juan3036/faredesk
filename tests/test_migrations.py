from pathlib import Path

import pytest

from faredesk.migrations import (
    MIGRATIONS_DIR,
    Migration,
    MigrationError,
    discover_migrations,
    parse_migration,
    pending_migrations,
)


def test_parse_migration_reads_version_and_name() -> None:
    migration = parse_migration(Path("002_fare_rule_chunks.sql"))

    assert migration.version == 2
    assert migration.name == "fare_rule_chunks"


@pytest.mark.parametrize("name", ["2_chunks.sql", "002-chunks.sql", "002_Chunks.sql"])
def test_parse_migration_rejects_bad_names(name: str) -> None:
    with pytest.raises(MigrationError, match="Invalid migration file name"):
        parse_migration(Path(name))


def test_discover_migrations_sorts_by_version(tmp_path: Path) -> None:
    for name in ["010_later.sql", "002_second.sql", "001_first.sql"]:
        (tmp_path / name).write_text("SELECT 1;", encoding="utf-8")

    versions = [migration.version for migration in discover_migrations(tmp_path)]

    assert versions == [1, 2, 10]


def test_discover_migrations_rejects_duplicate_versions(tmp_path: Path) -> None:
    for name in ["001_first.sql", "001_other.sql"]:
        (tmp_path / name).write_text("SELECT 1;", encoding="utf-8")

    with pytest.raises(MigrationError, match="share version 001"):
        discover_migrations(tmp_path)


def test_discover_migrations_reports_missing_folder(tmp_path: Path) -> None:
    with pytest.raises(MigrationError, match="not found"):
        discover_migrations(tmp_path / "missing")


def test_pending_migrations_skips_applied_and_keeps_order() -> None:
    migrations = [
        Migration(version=version, name=f"m{version}", path=Path(f"{version:03d}_m{version}.sql"))
        for version in [1, 2, 3]
    ]

    pending = pending_migrations(migrations, applied={1, 3})

    assert [migration.version for migration in pending] == [2]


def test_repository_migrations_are_valid() -> None:
    names = [migration.path.name for migration in discover_migrations(MIGRATIONS_DIR)]

    assert names[:2] == ["001_bookings.sql", "002_fare_rule_chunks.sql"]
