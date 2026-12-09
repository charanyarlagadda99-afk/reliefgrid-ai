import os
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration loaded from environment variables / .env."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "ReliefGrid AI"
    app_env: str = Field(default="development", alias="APP_ENV")
    app_host: str = "127.0.0.1"
    app_port: int = 8000

    database_url: str = Field(default="sqlite:///./reliefgrid.db", alias="DATABASE_URL")
    postgres_url: str = Field(default="", alias="POSTGRES_URL")
    postgres_url_non_pooling: str = Field(default="", alias="POSTGRES_URL_NON_POOLING")
    direct_database_url: str = Field(default="", alias="DIRECT_URL")
    auto_seed_on_startup: bool = Field(default=True, alias="AUTO_SEED_ON_STARTUP")
    allow_ephemeral_sqlite: bool = Field(default=False, alias="ALLOW_EPHEMERAL_SQLITE")
    cors_origins_raw: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173",
        alias="CORS_ORIGINS",
    )
    demo_reset_token: str = Field(default="", alias="DEMO_RESET_TOKEN")

    # Server-side Operator/Admin Authentication, Sessions & Security Controls
    require_operator_auth: bool = Field(default=False, alias="REQUIRE_OPERATOR_AUTH")
    public_read_only: bool = Field(default=False, alias="PUBLIC_READ_ONLY")
    auth_cookie_name: str = Field(default="reliefgrid_session", alias="AUTH_COOKIE_NAME")
    session_secret: str = Field(default="", alias="SESSION_SECRET")
    session_ttl_seconds: int = Field(default=28800, alias="SESSION_TTL_SECONDS")
    operator_username: str = Field(default="operator@reliefgrid.local", alias="OPERATOR_USERNAME")
    operator_password: str = Field(default="", alias="OPERATOR_PASSWORD")
    operator_password_hash: str = Field(default="", alias="OPERATOR_PASSWORD_HASH")
    admin_username: str = Field(default="admin@reliefgrid.local", alias="ADMIN_USERNAME")
    admin_password: str = Field(default="", alias="ADMIN_PASSWORD")
    admin_password_hash: str = Field(default="", alias="ADMIN_PASSWORD_HASH")
    operator_api_token: str = Field(default="", alias="OPERATOR_API_TOKEN")
    admin_api_token: str = Field(default="", alias="ADMIN_API_TOKEN")
    max_request_body_bytes: int = Field(default=1_048_576, alias="MAX_REQUEST_BODY_BYTES")
    ai_rate_limit_per_minute: int = Field(default=30, alias="AI_RATE_LIMIT_PER_MINUTE")

    # Google Services (Backend-only)
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-flash-lite-latest", alias="GEMINI_MODEL")
    gemini_fallback_model: str = Field(default="gemini-3.5-flash-lite", alias="GEMINI_FALLBACK_MODEL")
    gemini_use_interactions_api: bool = Field(default=False, alias="GEMINI_USE_INTERACTIONS_API")
    gemini_embedding_model: str = Field(default="gemini-embedding-001", alias="GEMINI_EMBEDDING_MODEL")
    gemini_timeout_seconds: float = Field(default=35.0, alias="GEMINI_TIMEOUT_SECONDS")
    gemini_cache_ttl_seconds: int = Field(default=300, alias="GEMINI_CACHE_TTL_SECONDS")
    google_translate_api_key: str = Field(default="", alias="GOOGLE_TRANSLATE_API_KEY")
    google_cloud_project: str = Field(default="", alias="GOOGLE_CLOUD_PROJECT")
    google_cloud_logging_format: bool = Field(default=True, alias="GOOGLE_CLOUD_LOGGING_FORMAT")

    # Open-Meteo weather integration
    open_meteo_base_url: str = Field(
        default="https://api.open-meteo.com/v1/forecast",
        alias="OPEN_METEO_BASE_URL",
    )
    weather_cache_ttl_seconds: int = Field(default=600, alias="WEATHER_CACHE_TTL_SECONDS")
    weather_failure_cache_ttl_seconds: int = Field(default=60, alias="WEATHER_FAILURE_CACHE_TTL_SECONDS")
    weather_timeout_seconds: float = Field(default=8.0, alias="WEATHER_TIMEOUT_SECONDS")

    # Transparent Priority Score Weights (must sum to 1.0)
    weight_severity: float = 0.22
    weight_criticality: float = 0.22
    weight_unserved_gap: float = 0.16
    weight_equity_deficit: float = 0.12
    weight_vulnerability: float = 0.12
    weight_population_log: float = 0.06
    weight_waiting_time: float = 0.05
    weight_accessibility: float = 0.05

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins_raw.split(",") if origin.strip()]

    @property
    def gemini_configured(self) -> bool:
        return bool(self.gemini_api_key and self.gemini_api_key.strip())

    @property
    def translate_configured(self) -> bool:
        return bool(self.google_translate_api_key and self.google_translate_api_key.strip())

    @property
    def effective_database_url(self) -> str:
        """Resolve PostgreSQL (Neon/Vercel) or local SQLite URL cleanly without silent serverless SQLite writes."""
        if self.database_url and self.database_url != "sqlite:///./reliefgrid.db":
            return self.database_url
        if self.postgres_url and self.postgres_url.strip():
            return self.postgres_url.strip()
        if os.environ.get("VERCEL") == "1" and not self.allow_ephemeral_sqlite:
            raise RuntimeError(
                "Vercel serverless deployment requires POSTGRES_URL or DATABASE_URL (PostgreSQL). "
                "Local filesystem SQLite is unsupported in read-only serverless functions."
            )
        return self.database_url

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() == "production"

    @property
    def effective_direct_database_url(self) -> str:
        """Prefer non-pooling direct Postgres URL for DDL migrations / dump-restore tasks."""
        for candidate in (self.postgres_url_non_pooling, self.direct_database_url):
            if candidate and candidate.strip():
                return candidate.strip()
        return self.effective_database_url

    @property
    def has_session_auth(self) -> bool:
        has_creds = any(
            val.strip()
            for val in (
                self.operator_password,
                self.operator_password_hash,
                self.admin_password,
                self.admin_password_hash,
            )
        )
        return len(self.session_secret.strip()) >= 16 and has_creds

    @property
    def has_token_auth(self) -> bool:
        return any(
            val.strip()
            for val in (self.operator_api_token, self.admin_api_token, self.demo_reset_token)
        )

    @property
    def auth_enforced(self) -> bool:
        """Production deployments always enforce authentication/fail-closed controls."""
        return self.is_production or self.require_operator_auth

    @property
    def read_only_mode(self) -> bool:
        """Fail closed into read-only mode if explicitly enabled or production lacks valid auth config."""
        if self.public_read_only:
            return True
        if self.auth_enforced and not (self.has_session_auth or self.has_token_auth):
            return True
        return False

    @property
    def operator_auth_configured(self) -> bool:
        return self.auth_enforced and (self.has_session_auth or self.has_token_auth)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
