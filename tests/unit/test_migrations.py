"""Migration discovery and ordering rules (pure, no database)."""

from pathlib import Path

import pytest

from app.repo.migrations import MIGRATIONS_DIR, Migration, MigrationError, discover, pending


def write(directory: Path, *names: str) -> None:
    for name in names:
        (directory / name).write_text(f"-- {name}\n")


def m(number: int, sql: str = "select 1;") -> Migration:
    return Migration(number, f"{number:03d}_m.sql", sql)


def test_repo_migrations_are_valid() -> None:
    migrations = discover(MIGRATIONS_DIR)
    assert migrations[0].filename == "001_init.sql"
    assert "create extension if not exists vector" in migrations[0].sql


def test_discover_orders_by_number(tmp_path: Path) -> None:
    write(tmp_path, "002_second.sql", "001_first.sql", "003_third.sql")
    assert [x.filename for x in discover(tmp_path)] == [
        "001_first.sql",
        "002_second.sql",
        "003_third.sql",
    ]


def test_discover_ignores_non_sql_files(tmp_path: Path) -> None:
    write(tmp_path, "001_first.sql", ".gitkeep", "README.md")
    assert len(discover(tmp_path)) == 1


@pytest.mark.parametrize(
    "names",
    [
        ("001_first.sql", "003_third.sql"),  # gap
        ("002_second.sql",),  # doesn't start at 1
        ("001_a.sql", "001_b.sql"),  # duplicate number
        ("1_first.sql",),  # not three digits
        ("001-first.sql",),  # bad separator
        ("001_First.sql",),  # uppercase
    ],
)
def test_discover_rejects_bad_sets(tmp_path: Path, names: tuple[str, ...]) -> None:
    write(tmp_path, *names)
    with pytest.raises(MigrationError):
        discover(tmp_path)


def test_checksum_changes_with_content() -> None:
    assert m(1, "select 1;").checksum != m(1, "select 2;").checksum
    assert m(1).checksum == m(1).checksum


def test_pending_on_empty_database() -> None:
    assert pending([m(1), m(2)], {}) == [m(1), m(2)]


def test_pending_skips_applied() -> None:
    assert pending([m(1), m(2)], {m(1).filename: m(1).checksum}) == [m(2)]


def test_pending_nothing_to_do() -> None:
    migrations = [m(1), m(2)]
    assert pending(migrations, {x.filename: x.checksum for x in migrations}) == []


def test_pending_rejects_edited_migration() -> None:
    with pytest.raises(MigrationError, match="edited"):
        pending([m(1, "select 'changed';")], {m(1).filename: m(1).checksum})


def test_pending_rejects_missing_file() -> None:
    with pytest.raises(MigrationError, match="missing"):
        pending([m(1)], {m(1).filename: m(1).checksum, "002_m.sql": "abc"})


def test_pending_rejects_out_of_order() -> None:
    with pytest.raises(MigrationError, match="older"):
        pending([m(1), m(2)], {m(2).filename: m(2).checksum})
