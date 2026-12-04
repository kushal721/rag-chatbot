"""Application settings, including every answer-pipeline threshold.

Every variable in `.env.example` has a typed field here with the default from the docs
(`docs/answer-pipeline.md` section 2 for thresholds). Secrets are `SecretStr`, so they never
appear in reprs, logs or dumps.
"""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Similarity = Annotated[float, Field(ge=0.0, le=1.0)]
PositiveInt = Annotated[int, Field(gt=0)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,  # `KEY=` in .env means "use the default", not ""
        extra="ignore",
    )

    # --- App ---
    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    business_config_path: Path = Path("app/business.json")
    business_timezone: str = "Asia/Kathmandu"

    # --- Database ---
    database_url: SecretStr | None = None
    test_database_url: SecretStr | None = None

    # --- LLM (ADR-0002) ---
    llm_provider: Literal["groq", "gemini"] = "groq"
    llm_model: str = ""
    llm_temperature: Annotated[float, Field(ge=0.0, le=2.0)] = 0.1
    llm_max_tool_rounds: Annotated[int, Field(ge=0)] = 3
    llm_timeout_seconds: Annotated[float, Field(gt=0, le=120)] = 30.0
    # Optional second provider, used when the first fails (ADR-0009). Empty = no fallback.
    llm_fallback_provider: Literal["groq", "gemini"] | None = None
    llm_fallback_model: str = ""
    groq_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None

    # --- Embeddings (ADR-0003) ---
    embedding_model: str = "gemini-embedding-001"
    embedding_dim: PositiveInt = 768

    # --- Answer pipeline thresholds (docs/answer-pipeline.md section 2) ---
    verified_direct_threshold: Similarity = 0.80
    verified_context_threshold: Similarity = 0.65
    retrieval_min_similarity: Similarity = 0.55
    retrieval_top_k: PositiveInt = 6
    retrieval_candidates: PositiveInt = 20
    group_similarity_threshold: Similarity = 0.75
    related_min_similarity: Similarity = 0.60
    max_question_chars: PositiveInt = 500
    max_questions_per_session_per_day: PositiveInt = 30
    max_questions_per_ip_per_day: PositiveInt = 100

    # --- Live data ---
    live_data_stale_days: PositiveInt = 14
    google_service_account_json: SecretStr | None = None
    google_service_account_json_b64: SecretStr | None = None

    # --- Privacy ---
    log_retention_days: PositiveInt = 90

    # --- Uploads ---
    max_upload_mb: PositiveInt = 10

    # --- Website crawler (#86) ---
    crawl_max_pages: PositiveInt = 100
    # Lets the crawler read private and loopback addresses (localhost); local development only.
    crawl_allow_private_hosts: bool = False

    # --- Security ---
    admin_password: SecretStr | None = None
    admin_token_secret: SecretStr | None = None
    admin_token_hours: PositiveInt = 12
    admin_login_max_attempts: PositiveInt = 5
    admin_login_window_minutes: PositiveInt = 15
    # Admin GET routes answer without a token (read-only public admin, ADR-0011). Changes always
    # need the token. Off by default: turn it on only when every visitor may read the log.
    admin_public_read: bool = False
    client_hash_secret: SecretStr | None = None
    cron_secret: SecretStr | None = None
    allowed_origins: Annotated[list[str], NoDecode] = ["http://localhost:5173"]

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("business_timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone: {value!r}") from exc
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.verified_context_threshold > self.verified_direct_threshold:
            raise ValueError("VERIFIED_CONTEXT_THRESHOLD must not exceed VERIFIED_DIRECT_THRESHOLD")
        if self.retrieval_top_k > self.retrieval_candidates:
            raise ValueError("RETRIEVAL_TOP_K must not exceed RETRIEVAL_CANDIDATES")
        if self.llm_fallback_provider == self.llm_provider:
            raise ValueError("LLM_FALLBACK_PROVIDER must differ from LLM_PROVIDER (or be empty)")
        return self

    def missing_production_settings(self) -> list[str]:
        """Names of settings the API server needs in production but that are not set.

        Checked when the server starts (`app.main.create_app`), not on every `Settings()`,
        so scripts such as the evaluation runner can run with only what they need.
        """
        if self.app_env != "production":
            return []
        required: dict[str, object] = {
            "DATABASE_URL": self.database_url,
            "GEMINI_API_KEY": self.gemini_api_key,  # embeddings always use Gemini
            "LLM_MODEL": self.llm_model or None,
            "ADMIN_PASSWORD": self.admin_password,
            "ADMIN_TOKEN_SECRET": self.admin_token_secret,
            "CRON_SECRET": self.cron_secret,
            "CLIENT_HASH_SECRET": self.client_hash_secret,
        }
        if "groq" in (self.llm_provider, self.llm_fallback_provider):
            required["GROQ_API_KEY"] = self.groq_api_key
        if self.llm_fallback_provider is not None:
            required["LLM_FALLBACK_MODEL"] = self.llm_fallback_model or None
        return [name for name, value in required.items() if value is None]


@lru_cache
def get_settings() -> Settings:
    return Settings()
