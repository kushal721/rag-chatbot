"""The migrations against real Postgres + pgvector: tables, indexes and constraints."""

import uuid

import psycopg
import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow

from app.repo.db import connect
from app.repo.migrations import Migration, MigrationError, apply, discover

TABLES = {
    "documents", "chunks", "question_groups", "verified_answers", "question_log",
    "live_datasets", "live_facts", "live_fact_history", "sheet_sync_log",
    "eval_cases", "eval_runs", "eval_results", "settings", "schema_migrations", "review_actions",
}  # fmt: skip


def vec(value: float = 0.1, dim: int = 768) -> str:
    return "[" + ",".join([str(value)] * dim) + "]"


async def scalar(
    db: AsyncConnection[DictRow], query: str, params: tuple[object, ...] = ()
) -> object:
    cur = await db.execute(query.encode(), params)
    row = await cur.fetchone()
    assert row is not None
    return next(iter(row.values()))


async def add_document(
    db: AsyncConnection[DictRow], slug: str = "abc-trek", version: int = 1
) -> str:
    return str(
        await scalar(
            db,
            "insert into documents (slug, title, version, effective_date) "
            "values (%s, 'ABC', %s, '2026-12-01') returning id",
            (slug, version),
        )
    )


async def add_group(db: AsyncConnection[DictRow]) -> str:
    return str(
        await scalar(
            db,
            "insert into question_groups (canonical_question, embedding, review_status) "
            "values ('How high is ABC?', %s, 'needs_review') returning id",
            (vec(),),
        )
    )


async def test_creates_all_tables(db: AsyncConnection[DictRow], schema: str) -> None:
    cur = await db.execute(
        "select table_name from information_schema.tables where table_schema = %s", (schema,)
    )
    assert {row["table_name"] for row in await cur.fetchall()} == TABLES
    assert await scalar(db, "select count(*) from pg_extension where extname = 'vector'") == 1


async def test_creates_search_indexes(db: AsyncConnection[DictRow], schema: str) -> None:
    cur = await db.execute(
        "select indexname, indexdef from pg_indexes where schemaname = %s", (schema,)
    )
    defs = {row["indexname"]: row["indexdef"] for row in await cur.fetchall()}
    for name in (
        "chunks_embedding_hnsw",
        "verified_answers_embedding_hnsw",
        "question_groups_embedding_hnsw",
    ):
        assert "USING hnsw" in defs[name] and "vector_cosine_ops" in defs[name]
    assert "USING gin" in defs["chunks_tsv_gin"]
    assert "question_groups_review_queue" in defs
    assert "question_log_client" in defs


async def test_apply_is_idempotent(database_url: str, schema: str) -> None:
    async with await connect(database_url, schema=schema) as conn:
        assert await apply(conn, discover()) == [m.filename for m in discover()]
        assert await apply(conn, discover()) == []


async def test_edited_migration_is_rejected(database_url: str, schema: str) -> None:
    async with await connect(database_url, schema=schema) as conn:
        await apply(conn, discover())
        original = discover()[0]
        edited = Migration(original.number, original.filename, original.sql + "\n-- edit\n")
        with pytest.raises(MigrationError, match="edited"):
            await apply(conn, [edited])


async def test_failed_migration_applies_nothing(database_url: str, schema: str) -> None:
    after = len(discover()) + 1
    broken = [*discover(), Migration(after, f"{after:03d}_broken.sql", "create table oops (;")]
    async with await connect(database_url, schema=schema) as conn:
        with pytest.raises(psycopg.errors.SyntaxError):
            await apply(conn, broken)
        await conn.rollback()
        # Schema-qualified: an unqualified name could resolve to public.documents on a
        # database whose public schema is already migrated (e.g. Supabase).
        cur = await conn.execute("select to_regclass(%s) as t", (f"{schema}.documents",))
        row = await cur.fetchone()
        assert row is not None and row["t"] is None


@pytest.mark.parametrize(
    ("query", "params"),
    [
        ("insert into question_log (question_masked, outcome) values ('q', 'bogus')", ()),
        (
            "insert into question_log (question_masked, outcome, final_confidence) "
            "values ('q', 'fallback', 101)",
            (),
        ),
        (
            "insert into question_log (question_masked, outcome, feedback) "
            "values ('q', 'answered', 2)",
            (),
        ),
        (
            "insert into question_groups (canonical_question, embedding, review_status) "
            "values ('q', %s, 'maybe')",
            (vec(),),
        ),
        (
            "insert into question_groups (canonical_question, embedding, review_status, flags) "
            "values ('q', %s, 'needs_review', '{spam}')",
            (vec(),),
        ),
        (
            "insert into live_datasets (name, title, key_field, fields) "
            "values ('Trek Prices', 't', 'key', '[]')",
            (),
        ),
        (
            "insert into eval_cases (question, expected_outcome) values ('q', 'guess')",
            (),
        ),
        (
            "insert into review_actions (action, edited, created_at) values ('liked', null, now())",
            (),
        ),
        (  # an approval says whether the draft was edited ...
            "insert into review_actions (action, created_at) values ('approved', now())",
            (),
        ),
        (  # ... and only an approval does
            "insert into review_actions (action, edited, created_at)"
            " values ('out_of_scope', false, now())",
            (),
        ),
    ],
)
async def test_check_constraints(
    db: AsyncConnection[DictRow], query: str, params: tuple[object, ...]
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        await db.execute(query.encode(), params)


async def test_embedding_dimension_enforced(db: AsyncConnection[DictRow]) -> None:
    with pytest.raises(psycopg.errors.DataException):
        await db.execute(
            "insert into question_groups (canonical_question, embedding, review_status) "
            "values ('q', %s, 'needs_review')",
            (vec(dim=3),),
        )


async def test_one_active_version_per_slug(db: AsyncConnection[DictRow]) -> None:
    await add_document(db, version=1)
    with pytest.raises(psycopg.errors.UniqueViolation):
        await add_document(db, version=2)
    await db.execute("update documents set status = 'superseded' where version = 1")
    await add_document(db, version=2)


async def test_verified_answer_superseded_once(db: AsyncConnection[DictRow]) -> None:
    insert = (
        "insert into verified_answers (question, answer_template, version, embedding, "
        "supersedes_id) values ('q', 'a', %s, %s, %s) returning id"
    )
    v1 = await scalar(db, insert, (1, vec(), None))
    await scalar(db, insert, (2, vec(), v1))
    with pytest.raises(psycopg.errors.UniqueViolation):
        await scalar(db, insert, (2, vec(), v1))


async def test_chunk_full_text_and_cascade(db: AsyncConnection[DictRow]) -> None:
    doc = await add_document(db)
    await db.execute(
        "insert into chunks (document_id, chunk_index, heading_path, text, embedding) "
        "values (%s, 0, 'Annapurna Base Camp > Itinerary', 'Day 6: trek to base camp.', %s)",
        (doc, vec()),
    )
    found = await scalar(
        db,
        "select count(*) from chunks where tsv @@ websearch_to_tsquery('english', %s)",
        ("annapurna itinerary",),
    )
    assert found == 1
    await db.execute("delete from documents where id = %s", (doc,))
    assert await scalar(db, "select count(*) from chunks") == 0


async def test_log_retention_keeps_group(db: AsyncConnection[DictRow]) -> None:
    group = await add_group(db)
    log_id = await scalar(
        db,
        "insert into question_log (group_id, question_masked, outcome) "
        "values (%s, 'How high is ABC?', 'fallback') returning id",
        (group,),
    )
    await db.execute("update question_groups set latest_log_id = %s where id = %s", (log_id, group))
    await db.execute("delete from question_log where id = %s", (log_id,))
    cur = await db.execute(
        "select latest_log_id, ask_count from question_groups where id = %s", (group,)
    )
    row = await cur.fetchone()
    assert row == {"latest_log_id": None, "ask_count": 1}


async def test_public_id_generated(db: AsyncConnection[DictRow]) -> None:
    public_id = await scalar(
        db,
        "insert into question_log (question_masked, outcome) values ('q', 'answered') "
        "returning public_id",
    )
    assert isinstance(public_id, uuid.UUID)
