"""Numbered SQL migrations: discovery and checks (pure) plus applying them (Postgres).

Files live in `db/migrations/` as `NNN_name.sql`, numbered 001, 002, ... without gaps.
Each applied file's SHA-256 is recorded in `schema_migrations`; if an applied file is later
edited, nothing runs. Never edit an applied migration (AGENTS.md section 9): add a new one.
"""

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import tuple_row

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "db" / "migrations"
_NAME = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")

# Transaction-level advisory lock so two concurrent runs can't apply the same migration.
# (Session-level locks are unsafe behind Supabase's transaction pooler.)
_LOCK_ID = 472_901_337


class MigrationError(Exception):
    """The migration files or the recorded history are inconsistent; nothing was applied."""


@dataclass(frozen=True)
class Migration:
    number: int
    filename: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()


def discover(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Read migration files in order; names must be `NNN_name.sql` numbered 1..n."""
    migrations: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        match = _NAME.match(path.name)
        if match is None:
            raise MigrationError(f"{path.name}: name must look like 001_short_name.sql")
        migrations.append(Migration(int(match.group(1)), path.name, path.read_text("utf-8")))
    numbers = [m.number for m in migrations]
    expected = list(range(1, len(migrations) + 1))
    if numbers != expected:
        raise MigrationError(f"migration numbers must be {expected} with no gaps, got {numbers}")
    return migrations


def pending(migrations: Sequence[Migration], applied: Mapping[str, str]) -> list[Migration]:
    """Migrations still to apply, given `applied` = {filename: checksum} from the database.

    Raises if an applied file was edited or deleted, or if an unapplied migration is
    numbered before one that is already applied.
    """
    by_name = {m.filename: m for m in migrations}
    for filename, checksum in applied.items():
        migration = by_name.get(filename)
        if migration is None:
            raise MigrationError(f"{filename} was applied but its file is missing")
        if migration.checksum != checksum:
            raise MigrationError(
                f"{filename} was edited after it was applied; add a new migration instead"
            )
    todo = [m for m in migrations if m.filename not in applied]
    newest_applied = max((by_name[f].number for f in applied), default=0)
    if todo and todo[0].number < newest_applied:
        raise MigrationError(
            f"{todo[0].filename} is older than already-applied migrations; renumber it"
        )
    return todo


async def apply(conn: AsyncConnection[Any], migrations: Sequence[Migration]) -> list[str]:
    """Apply pending migrations in one transaction; return the filenames applied.

    Postgres DDL is transactional, so either every pending migration is applied or none.
    """
    async with conn.transaction():
        await conn.execute("select pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        await conn.execute(
            """
            create table if not exists schema_migrations (
              filename   text primary key,
              checksum   text not null,
              applied_at timestamptz not null default now()
            )
            """
        )
        async with conn.cursor(row_factory=tuple_row) as cur:
            await cur.execute("select filename, checksum from schema_migrations")
            applied = {str(name): str(checksum) for name, checksum in await cur.fetchall()}
        todo = pending(migrations, applied)
        for migration in todo:
            # Trusted file content from the repo; bytes because it isn't a literal string.
            await conn.execute(migration.sql.encode())
            await conn.execute(
                "insert into schema_migrations (filename, checksum) values (%s, %s)",
                (migration.filename, migration.checksum),
            )
    return [m.filename for m in todo]
