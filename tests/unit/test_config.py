"""Settings: defaults from the docs, env parsing, validation, secrets handling."""

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings

ROOT = Path(__file__).resolve().parents[2]
ENV_EXAMPLE = ROOT / ".env.example"

PRODUCTION_SECRETS = {
    "DATABASE_URL": "postgresql://u:p@db.example:6543/postgres",
    "GEMINI_API_KEY": "gemini-test-key",
    "GROQ_API_KEY": "groq-test-key",
    "LLM_MODEL": "some-model",
    "ADMIN_PASSWORD": "correct horse battery staple",
    "ADMIN_TOKEN_SECRET": "token-secret",
    "CRON_SECRET": "cron-secret",
    "CLIENT_HASH_SECRET": "client-hash-secret",
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's shell environment out of these tests."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def make(**env: str) -> Settings:
    return Settings(_env_file=None, **{k.lower(): v for k, v in env.items()})  # type: ignore[arg-type]


def test_defaults_match_docs() -> None:
    s = make()
    assert s.app_env == "development"
    assert s.business_timezone == "Asia/Kathmandu"
    assert s.llm_provider == "groq"
    assert s.llm_temperature == 0.1
    assert s.llm_max_tool_rounds == 3
    assert s.embedding_model == "gemini-embedding-001"
    assert s.embedding_dim == 768
    # docs/answer-pipeline.md section 2
    assert s.verified_direct_threshold == 0.80
    assert s.verified_context_threshold == 0.65
    assert s.retrieval_min_similarity == 0.55
    assert s.retrieval_top_k == 6
    assert s.retrieval_candidates == 20
    assert s.group_similarity_threshold == 0.75
    assert s.max_question_chars == 500
    assert s.max_questions_per_session_per_day == 30
    assert s.max_questions_per_ip_per_day == 100
    assert s.live_data_stale_days == 14
    assert s.log_retention_days == 90
    assert s.max_upload_mb == 10
    assert s.admin_token_hours == 12
    assert s.admin_login_max_attempts == 5
    assert s.admin_login_window_minutes == 15
    assert s.allowed_origins == ["http://localhost:5173"]
    assert s.database_url is None
    assert s.groq_api_key is None


def test_env_example_lists_exactly_the_settings() -> None:
    keys = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", ENV_EXAMPLE.read_text(), flags=re.MULTILINE))
    fields = {name.upper() for name in Settings.model_fields}
    assert keys == fields


def test_env_example_loads_with_inline_comments() -> None:
    s = Settings(_env_file=ENV_EXAMPLE)  # type: ignore[call-arg]
    assert s.app_env == "development"
    assert s.llm_provider == "groq"
    assert s.verified_direct_threshold == 0.80
    assert s.llm_model == ""
    assert s.groq_api_key is None  # empty value -> default, not ""
    assert s.allowed_origins == ["http://localhost:5173"]


def test_reads_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("RETRIEVAL_TOP_K", "8")
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://localhost:5173, https://demo.vercel.app")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.llm_provider == "gemini"
    assert s.retrieval_top_k == 8
    assert s.allowed_origins == ["http://localhost:5173", "https://demo.vercel.app"]


@pytest.mark.parametrize(
    "env",
    [
        {"APP_ENV": "staging"},
        {"LLM_PROVIDER": "openai"},
        {"BUSINESS_TIMEZONE": "Mars/Olympus_Mons"},
        {"VERIFIED_DIRECT_THRESHOLD": "1.5"},
        {"RETRIEVAL_MIN_SIMILARITY": "-0.1"},
        {"VERIFIED_DIRECT_THRESHOLD": "0.80", "VERIFIED_CONTEXT_THRESHOLD": "0.90"},
        {"RETRIEVAL_TOP_K": "30", "RETRIEVAL_CANDIDATES": "20"},
        {"RETRIEVAL_TOP_K": "0"},
        {"MAX_QUESTION_CHARS": "0"},
        {"MAX_QUESTIONS_PER_IP_PER_DAY": "-1"},
        {"EMBEDDING_DIM": "0"},
        {"LLM_TEMPERATURE": "3"},
        {"LLM_FALLBACK_PROVIDER": "groq"},  # same as LLM_PROVIDER
        {"LLM_FALLBACK_PROVIDER": "openai"},
        {"LLM_TIMEOUT_SECONDS": "0"},
    ],
)
def test_rejects_invalid_values(env: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        make(**env)


def test_equal_direct_and_context_thresholds_allowed() -> None:
    s = make(VERIFIED_DIRECT_THRESHOLD="0.9", VERIFIED_CONTEXT_THRESHOLD="0.9")
    assert s.verified_context_threshold == s.verified_direct_threshold


def test_secrets_are_never_printed() -> None:
    s = make(ADMIN_PASSWORD="hunter2-secret", DATABASE_URL="postgresql://u:pw-secret@h/db")
    text = repr(s) + str(s) + s.model_dump_json()
    assert "hunter2-secret" not in text
    assert "pw-secret" not in text
    assert s.admin_password is not None
    assert s.admin_password.get_secret_value() == "hunter2-secret"


def test_development_needs_no_secrets() -> None:
    assert make().missing_production_settings() == []


def test_production_lists_missing_secrets() -> None:
    missing = make(APP_ENV="production").missing_production_settings()
    assert set(missing) == set(PRODUCTION_SECRETS)


def test_production_complete_config_passes() -> None:
    assert make(APP_ENV="production", **PRODUCTION_SECRETS).missing_production_settings() == []


def test_production_gemini_provider_does_not_need_groq_key() -> None:
    env = {k: v for k, v in PRODUCTION_SECRETS.items() if k != "GROQ_API_KEY"}
    s = make(APP_ENV="production", LLM_PROVIDER="gemini", **env)
    assert s.missing_production_settings() == []


def test_fallback_defaults_off() -> None:
    s = make()
    assert s.llm_fallback_provider is None
    assert s.llm_fallback_model == ""
    assert s.llm_timeout_seconds == 30.0


def test_production_fallback_needs_its_model_and_key() -> None:
    env = {k: v for k, v in PRODUCTION_SECRETS.items() if k != "GROQ_API_KEY"}
    s = make(APP_ENV="production", LLM_PROVIDER="gemini", LLM_FALLBACK_PROVIDER="groq", **env)
    assert set(s.missing_production_settings()) == {"GROQ_API_KEY", "LLM_FALLBACK_MODEL"}
    s = make(
        APP_ENV="production",
        LLM_FALLBACK_PROVIDER="gemini",
        LLM_FALLBACK_MODEL="gemini-x",
        **PRODUCTION_SECRETS,
    )
    assert s.missing_production_settings() == []
