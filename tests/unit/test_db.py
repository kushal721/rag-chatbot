"""Connection settings (no database needed: the pool isn't opened)."""

import pytest

from app.repo.db import create_pool


def test_rejects_unsafe_schema_name() -> None:
    with pytest.raises(ValueError, match="invalid schema name"):
        create_pool("postgresql://u:p@localhost/db", schema="t; drop table x")


def test_disables_prepared_statements_for_supabase_pooler() -> None:
    pool = create_pool("postgresql://u:p@localhost/db", schema="t_abc")
    assert pool.kwargs["prepare_threshold"] is None
    assert pool.kwargs["options"] == "-c search_path=t_abc,public"
