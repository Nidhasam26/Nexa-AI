"""Environment-driven application configuration."""

from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve repository root `.env` if present, without requiring it to exist.
_REPO_ROOT = Path(__file__).resolve().parents[4]
_DEFAULT_ENV_FILE = _REPO_ROOT / ".env"

HOOK_CANCEL_GRACE_MAX_SECONDS: float = 1.0
ACTIVE_TURN_HOOK_OUTER_MARGIN_SECONDS: float = 0.5
DB_PROBE_SETTLE_MAX_SECONDS: float = 2.0
FINAL_CLEANUP_ALLOWANCE_SECONDS: float = 1.0


class Settings(BaseSettings):
    """Typed runtime settings loaded from environment variables or `.env`."""

    model_config = SettingsConfigDict(
        env_prefix="NEXA_",
        env_file=str(_DEFAULT_ENV_FILE) if _DEFAULT_ENV_FILE.exists() else None,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = Field(default="Nexa-AI", description="Display name of the service.")
    env: Literal["development", "testing", "staging", "production"] = Field(
        default="development",
        description="Runtime environment identifier.",
    )
    debug: bool = Field(default=False, description="Enable FastAPI debug mode.")
    host: str = Field(default="127.0.0.1", description="Bind host for local server.")
    port: int = Field(default=8000, ge=1, le=65535, description="Bind port for local server.")

    cors_origins: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000",
        description="Comma-separated list of allowed CORS origins.",
    )
    allowed_hosts: str = Field(
        default="localhost,127.0.0.1,testserver",
        description="Comma-separated list of allowed Host header values.",
    )
    max_request_body_bytes: int = Field(
        default=1_048_576,
        ge=1024,
        le=52_428_800,
        description="Maximum permitted HTTP request body size in bytes (default 1 MiB).",
    )
    security_hsts_enabled: bool = Field(
        default=False,
        description="Enable HSTS header on HTTPS requests.",
    )
    security_hsts_max_age: int = Field(
        default=31_536_000,
        ge=0,
        le=63_072_000,
        description="HSTS max-age directive in seconds when HSTS is enabled.",
    )
    security_trust_proxy_proto: bool = Field(
        default=False,
        description="Trust X-Forwarded-Proto header for HTTPS detection behind a TLS proxy.",
    )
    security_trusted_proxies: str = Field(
        default="",
        description=(
            "Comma-separated list of trusted proxy IPs/CIDRs permitted to supply "
            "X-Forwarded-For. Empty disables X-Forwarded-For parsing completely."
        ),
    )
    security_shared_bff_proxies: str = Field(
        default="",
        description=(
            "Comma-separated list of shared BFF proxy IPs/CIDRs (e.g. 127.0.0.1,::1) "
            "used when running without an outer reverse proxy so aggregate BFF limits "
            "apply instead of restrictive single-browser IP caps."
        ),
    )
    rate_limit_enabled: bool = Field(
        default=True,
        description="Enable in-process sliding-window application rate limiting.",
    )
    rate_limit_login_account_requests: int = Field(
        default=10,
        ge=1,
        le=1000,
        description="Maximum login attempts per normalized email hash per window.",
    )
    rate_limit_login_ip_requests: int = Field(
        default=30,
        ge=1,
        le=5000,
        description="Maximum login attempts per individual client IP per window.",
    )
    rate_limit_shared_bff_login_requests: int = Field(
        default=120,
        ge=1,
        le=10_000,
        description="Aggregate login safety ceiling per shared BFF proxy peer per window.",
    )
    rate_limit_login_window_seconds: int = Field(
        default=60,
        ge=10,
        le=3600,
        description="Sliding window duration in seconds for /api/v1/auth/login.",
    )
    rate_limit_register_account_requests: int = Field(
        default=5,
        ge=1,
        le=500,
        description="Maximum registration attempts per normalized email hash per window.",
    )
    rate_limit_register_ip_requests: int = Field(
        default=10,
        ge=1,
        le=500,
        description="Maximum registration attempts per individual client IP per window.",
    )
    rate_limit_shared_bff_register_requests: int = Field(
        default=60,
        ge=1,
        le=5000,
        description="Aggregate registration safety ceiling per shared BFF proxy peer per window.",
    )
    rate_limit_register_window_seconds: int = Field(
        default=300,
        ge=10,
        le=3600,
        description="Sliding window duration in seconds for /api/v1/auth/register.",
    )
    rate_limit_refresh_family_requests: int = Field(
        default=30,
        ge=1,
        le=1000,
        description="Maximum valid refresh rotations per session family_id per window.",
    )
    rate_limit_refresh_ip_requests: int = Field(
        default=60,
        ge=1,
        le=5000,
        description="Maximum refresh calls per individual client IP per window.",
    )
    rate_limit_shared_bff_refresh_requests: int = Field(
        default=300,
        ge=1,
        le=10_000,
        description="Aggregate refresh safety ceiling per shared BFF proxy peer per window.",
    )
    rate_limit_refresh_window_seconds: int = Field(
        default=60,
        ge=10,
        le=3600,
        description="Sliding window duration in seconds for /api/v1/auth/refresh.",
    )
    rate_limit_turns_requests: int = Field(
        default=20,
        ge=1,
        le=1000,
        description="Maximum AI turn requests (streaming + non-streaming) per user per window.",
    )
    rate_limit_turns_window_seconds: int = Field(
        default=60,
        ge=10,
        le=3600,
        description="Sliding window duration in seconds for AI turn endpoints.",
    )
    rate_limit_agents_requests: int = Field(
        default=30,
        ge=1,
        le=1000,
        description="Maximum agent and conversation-binding mutation requests per user per window.",
    )
    rate_limit_agents_window_seconds: int = Field(
        default=60,
        ge=10,
        le=3600,
        description="Sliding window duration in seconds for agent mutation endpoints.",
    )
    rate_limit_knowledge_mutation_requests: int = Field(
        default=60,
        ge=1,
        le=1000,
        description="Maximum knowledge mutation requests per user per window.",
    )
    rate_limit_knowledge_mutation_window_seconds: int = Field(
        default=60,
        ge=10,
        le=3600,
        description="Sliding window duration in seconds for knowledge mutation endpoints.",
    )
    rate_limit_knowledge_ingestion_requests: int = Field(
        default=10,
        ge=1,
        le=500,
        description="Maximum knowledge acquisition/indexing requests per user per window.",
    )
    rate_limit_knowledge_ingestion_window_seconds: int = Field(
        default=60,
        ge=10,
        le=3600,
        description="Sliding window duration in seconds for knowledge ingestion endpoints.",
    )
    rate_limit_knowledge_query_requests: int = Field(
        default=60,
        ge=1,
        le=1000,
        description="Maximum knowledge graph/semantic query requests per user per window.",
    )
    rate_limit_knowledge_query_window_seconds: int = Field(
        default=60,
        ge=10,
        le=3600,
        description="Sliding window duration in seconds for knowledge query endpoints.",
    )
    rate_limit_max_keys: int = Field(
        default=10_000,
        ge=100,
        le=100_000,
        description="Maximum tracked in-memory rate-limit bucket keys (fail-closed ceiling).",
    )
    rate_limit_max_total_entries: int = Field(
        default=200_000,
        ge=1_000,
        le=2_000_000,
        description="Maximum total stored timestamps across all in-memory rate-limit buckets.",
    )
    docs_enabled: bool | None = Field(
        default=None,
        description=(
            "Override OpenAPI docs exposure. Defaults to enabled outside production "
            "and disabled in production."
        ),
    )
    max_background_tasks: int = Field(
        default=16,
        ge=1,
        le=256,
        description="Maximum concurrent in-process background tasks.",
    )
    task_shutdown_timeout_seconds: float = Field(
        default=5.0,
        gt=0.0,
        le=60.0,
        description="Graceful drain timeout in seconds before cancelling pending tasks.",
    )
    active_turn_shutdown_timeout_seconds: float = Field(
        default=3.0,
        ge=0.5,
        le=30.0,
        description="Maximum seconds to wait for active inference turns during shutdown.",
    )
    provider_shutdown_timeout_seconds: float = Field(
        default=3.0,
        ge=0.5,
        le=15.0,
        description="Maximum seconds to wait for inference provider cleanup during shutdown.",
    )

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO",
        description="Minimum log severity level.",
    )
    log_format: Literal["json", "console"] = Field(
        default="json",
        description="Structured output format for logs.",
    )

    secret_key: SecretStr | None = Field(
        default=None,
        description="Application secret key. Must be supplied via environment outside tests.",
    )
    auth_access_token_ttl_seconds: int = Field(
        default=900,
        ge=60,
        le=3600,
        description="Lifetime of signed JWT access tokens in seconds (default 15 minutes).",
    )
    auth_refresh_token_ttl_seconds: int = Field(
        default=604_800,
        ge=300,
        le=2_592_000,
        description="Lifetime of rotating refresh sessions in seconds (default 7 days).",
    )
    auth_jwt_issuer: str = Field(
        default="nexa-ai",
        min_length=1,
        max_length=128,
        description="Expected JWT issuer ('iss') claim.",
    )
    auth_jwt_audience: str = Field(
        default="nexa-ai-api",
        min_length=1,
        max_length=128,
        description="Expected JWT audience ('aud') claim.",
    )
    auth_refresh_cookie_name: str = Field(
        default="nexa_refresh_token",
        min_length=1,
        max_length=64,
        description="HttpOnly cookie name carrying the opaque refresh token.",
    )
    auth_csrf_cookie_name: str = Field(
        default="nexa_csrf_token",
        min_length=1,
        max_length=64,
        description="Double-submit CSRF cookie name paired with X-CSRF-Token header.",
    )
    auth_refresh_cookie_path: str = Field(
        default="/api/v1/auth",
        min_length=1,
        max_length=128,
        description="Cookie Path scope for the HttpOnly refresh token cookie.",
    )
    auth_csrf_cookie_path: str = Field(
        default="/",
        min_length=1,
        max_length=128,
        description="Cookie Path scope for the readable double-submit CSRF cookie.",
    )
    auth_refresh_cookie_secure: bool | None = Field(
        default=None,
        description=(
            "Force Secure flag on auth cookies. Defaults to True in production/staging "
            "and False in development/testing."
        ),
    )
    auth_refresh_cookie_samesite: Literal["lax", "strict", "none"] = Field(
        default="lax",
        description="SameSite attribute for auth cookies.",
    )
    auth_max_active_sessions_per_user: int = Field(
        default=10,
        ge=1,
        le=100,
        description="Maximum simultaneous active refresh sessions per user.",
    )
    auth_session_prune_retention_seconds: int = Field(
        default=86_400,
        ge=0,
        le=2_592_000,
        description=(
            "Retention grace period in seconds before pruning expired or dead-family "
            "auth_sessions rows."
        ),
    )
    database_url: SecretStr | None = Field(
        default=None,
        description="SQLAlchemy PostgreSQL connection URL.",
    )
    db_pool_size: int = Field(
        default=5,
        ge=1,
        le=50,
        description="SQLAlchemy persistent connection pool size.",
    )
    db_max_overflow: int = Field(
        default=5,
        ge=0,
        le=50,
        description="Maximum temporary overflow connections above pool size.",
    )
    db_pool_timeout: int = Field(
        default=10,
        ge=1,
        le=120,
        description="Seconds to wait for a pooled database connection.",
    )
    db_pool_recycle: int = Field(
        default=1800,
        ge=60,
        le=86400,
        description="Seconds before recycling idle database connections.",
    )
    db_connect_timeout: int = Field(
        default=3,
        ge=1,
        le=30,
        description="PostgreSQL TCP connection timeout in seconds.",
    )
    db_statement_timeout_ms: int = Field(
        default=15_000,
        ge=1_000,
        le=120_000,
        description="PostgreSQL runtime statement_timeout in milliseconds.",
    )
    db_lock_timeout_ms: int = Field(
        default=5_000,
        ge=500,
        le=60_000,
        description="PostgreSQL runtime lock_timeout in milliseconds.",
    )
    db_idle_in_transaction_timeout_ms: int = Field(
        default=30_000,
        ge=5_000,
        le=300_000,
        description="PostgreSQL idle_in_transaction_session_timeout in milliseconds.",
    )
    db_health_check_timeout_seconds: float = Field(
        default=3.0,
        ge=0.5,
        le=30.0,
        description="Maximum wall-clock and query timeout in seconds for DB health probes.",
    )
    db_migration_lock_timeout_ms: int = Field(
        default=5_000,
        ge=1_000,
        le=60_000,
        description="PostgreSQL lock_timeout in milliseconds for Alembic DDL migrations.",
    )
    db_migration_statement_timeout_ms: int = Field(
        default=60_000,
        ge=5_000,
        le=600_000,
        description="PostgreSQL statement_timeout in milliseconds for Alembic migrations.",
    )
    db_echo: bool = Field(
        default=False,
        description="Enable SQLAlchemy SQL statement logging.",
    )
    qdrant_url: str | None = Field(
        default=None,
        description="Qdrant HTTP endpoint URL.",
    )
    qdrant_api_key: SecretStr | None = Field(
        default=None,
        description="Optional Qdrant API key.",
    )
    qdrant_timeout_seconds: float = Field(
        default=10.0,
        gt=0.0,
        le=60.0,
        description="Maximum timeout in seconds for Qdrant HTTP requests.",
    )
    qdrant_collection_prefix: str = Field(
        default="nexa_segments",
        min_length=1,
        max_length=64,
        description="Prefix for Qdrant vector collection names.",
    )
    embedding_provider: Literal["none", "mock", "gemini"] = Field(
        default="none",
        description="Active embedding provider ('none', 'mock', or 'gemini').",
    )
    embedding_model: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "Embedding model identifier. Defaults to 'gemini-embedding-001' "
            "for Gemini and 'nexa-mock-embed-v1' for mock."
        ),
    )
    embedding_dimensions: int = Field(
        default=768,
        ge=16,
        le=4096,
        description="Expected embedding vector dimensionality.",
    )
    semantic_worker_poll_interval_seconds: float = Field(
        default=5.0,
        gt=0.0,
        le=300.0,
        description="Polling interval in seconds for the semantic indexing outbox worker.",
    )
    semantic_worker_batch_size: int = Field(
        default=10,
        ge=1,
        le=50,
        description="Maximum outbox jobs claimed per worker poll batch.",
    )
    semantic_worker_lease_seconds: float = Field(
        default=60.0,
        gt=5.0,
        le=600.0,
        description="Lease duration in seconds for claimed semantic indexing jobs.",
    )

    inference_provider: Literal["none", "mock", "gemini"] = Field(
        default="none",
        description="Active AI inference provider ('none', 'mock', or 'gemini').",
    )
    inference_default_model: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "Default model identifier for the configured inference provider. "
            "Defaults to 'gemini-3.5-flash-lite' for Gemini and 'nexa-mock-v1' for mock."
        ),
    )
    inference_timeout_seconds: float = Field(
        default=30.0,
        gt=0.0,
        le=120.0,
        description="Maximum timeout in seconds for an external AI inference request.",
    )
    inference_stream_heartbeat_seconds: float = Field(
        default=15.0,
        gt=0.0,
        le=60.0,
        description="Interval in seconds between SSE keep-alive heartbeat comments.",
    )
    inference_stream_idle_timeout_seconds: float = Field(
        default=30.0,
        gt=0.0,
        le=120.0,
        description="Maximum idle read timeout in seconds between upstream streaming chunks.",
    )
    inference_stream_max_duration_seconds: float = Field(
        default=180.0,
        gt=0.0,
        le=600.0,
        description="Hard upper bound in seconds for total SSE turn streaming duration.",
    )
    inference_max_history_messages: int = Field(
        default=50,
        ge=1,
        le=200,
        description="Maximum number of recent conversation messages included per inference turn.",
    )
    inference_max_output_tokens: int = Field(
        default=2048,
        ge=1,
        le=8192,
        description="Default and upper cap for model max_output_tokens per inference turn.",
    )
    inference_max_concurrent_turns_per_user: int = Field(
        default=2,
        ge=1,
        le=50,
        description="Maximum simultaneous active AI turns per user across conversations.",
    )
    inference_max_concurrent_turns_global: int = Field(
        default=20,
        ge=1,
        le=500,
        description="Global in-process maximum simultaneous active AI turns across all users.",
    )
    inference_system_prompt: str | None = Field(
        default=None,
        max_length=8192,
        description="Optional default system instruction prepended to inference turns.",
    )
    inference_allowed_models: str = Field(
        default="",
        description=(
            "Comma-separated allowlist of inference model identifiers permitted for "
            "system agent model overrides."
        ),
    )
    agents_max_per_user: int = Field(
        default=25,
        ge=1,
        le=500,
        description="Maximum number of non-deleted private agents permitted per user.",
    )
    agent_max_instructions_length: int = Field(
        default=8192,
        ge=256,
        le=8192,
        description="Maximum permitted character length for agent system instructions.",
    )
    knowledge_grounding_enabled: bool = Field(
        default=True,
        description=(
            "Master server switch enabling opt-in knowledge-grounded agent execution "
            "(agents must still explicitly opt in via metadata['knowledge']['enabled']=true)."
        ),
    )
    knowledge_grounding_max_execution_seconds: float = Field(
        default=2.0,
        ge=0.1,
        le=10.0,
        description="Maximum deterministic inference execution seconds per grounded agent turn.",
    )
    knowledge_grounding_semantic_timeout_seconds: float = Field(
        default=2.0,
        ge=0.1,
        le=10.0,
        description="Maximum semantic search timeout seconds per grounded agent turn.",
    )
    knowledge_grounding_max_context_chars: int = Field(
        default=6000,
        ge=1024,
        le=16_384,
        description=(
            "Maximum character length of the grounded knowledge context injected into "
            "model system instructions."
        ),
    )
    knowledge_grounding_max_seed_entities: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum seed entities matched during agent perception per turn.",
    )
    research_enabled: bool = Field(
        default=False,
        description=(
            "Enable bounded outbound HTTPS/HTTP research fetching for public URLs and "
            "configured web-research backends."
        ),
    )
    research_timeout_seconds: float = Field(
        default=5.0,
        ge=0.5,
        le=30.0,
        description="Maximum HTTP timeout in seconds per outbound research fetch.",
    )
    research_max_sources: int = Field(
        default=5,
        ge=1,
        le=10,
        description="Maximum number of web sources retained per research turn.",
    )
    research_search_provider: Literal["none", "tavily", "brave", "public_web"] = Field(
        default="none",
        description=(
            "External web search provider for open-web research "
            "('none', 'tavily', 'brave', 'public_web')."
        ),
    )
    research_search_api_key: SecretStr | None = Field(
        default=None,
        description=(
            "API key for configured external web search provider when "
            "NEXA_RESEARCH_ENABLED=true and NEXA_RESEARCH_SEARCH_PROVIDER!='none'."
        ),
    )
    research_search_base_url: str | None = Field(
        default=None,
        max_length=256,
        description="Optional REST endpoint override for configured web search provider.",
    )
    knowledge_grounding_max_facts: int = Field(
        default=25,
        ge=1,
        le=100,
        description="Maximum structured facts selected into model context per turn.",
    )
    knowledge_grounding_max_derived_facts: int = Field(
        default=25,
        ge=1,
        le=100,
        description="Maximum deterministically derived facts selected into model context per turn.",
    )
    knowledge_grounding_max_semantic_hits: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum semantic document excerpts selected into model context per turn.",
    )
    knowledge_grounding_semantic_score_threshold: float | None = Field(
        default=None,
        ge=-1.0,
        le=1.0,
        description=(
            "Optional minimum cosine similarity score required for semantic vector hits "
            "during grounded turns."
        ),
    )
    gemini_api_key: SecretStr | None = Field(
        default=None,
        description="Google Gemini API key (required when NEXA_INFERENCE_PROVIDER='gemini').",
    )
    gemini_base_url: str = Field(
        default="https://generativelanguage.googleapis.com/v1beta",
        min_length=8,
        max_length=256,
        description="Base URL for Google Gemini Generative Language REST API.",
    )

    @field_validator("knowledge_grounding_semantic_score_threshold", mode="before")
    @classmethod
    def _coerce_blank_optional_float(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _validate_timeout_relationships(self) -> Self:
        if self.db_lock_timeout_ms > self.db_statement_timeout_ms:
            raise ValueError(
                "NEXA_DB_LOCK_TIMEOUT_MS must be less than or equal to "
                "NEXA_DB_STATEMENT_TIMEOUT_MS."
            )
        if self.db_idle_in_transaction_timeout_ms < self.db_statement_timeout_ms:
            raise ValueError(
                "NEXA_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS must be greater than or equal to "
                "NEXA_DB_STATEMENT_TIMEOUT_MS."
            )
        if self.db_migration_lock_timeout_ms > self.db_migration_statement_timeout_ms:
            raise ValueError(
                "NEXA_DB_MIGRATION_LOCK_TIMEOUT_MS must be less than or equal to "
                "NEXA_DB_MIGRATION_STATEMENT_TIMEOUT_MS."
            )
        return self

    @property
    def max_lifespan_shutdown_budget_seconds(self) -> float:
        """Maximum waiting budget in seconds for lifespan shutdown stages (not guaranteed exit)."""
        turn_outer = (
            self.active_turn_shutdown_timeout_seconds + ACTIVE_TURN_HOOK_OUTER_MARGIN_SECONDS
        )
        turn_wait = turn_outer + min(HOOK_CANCEL_GRACE_MAX_SECONDS, turn_outer)
        task_wait = 2.0 * self.task_shutdown_timeout_seconds
        provider_wait = self.provider_shutdown_timeout_seconds + min(
            HOOK_CANCEL_GRACE_MAX_SECONDS,
            self.provider_shutdown_timeout_seconds,
        )
        db_wait = (
            min(self.db_health_check_timeout_seconds, DB_PROBE_SETTLE_MAX_SECONDS)
            + FINAL_CLEANUP_ALLOWANCE_SECONDS
        )
        return round(turn_wait + task_wait + provider_wait + db_wait, 3)

    @property
    def cors_origin_list(self) -> list[str]:
        """Return parsed, non-empty CORS origins."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def allowed_host_list(self) -> list[str]:
        """Return parsed, non-empty trusted host entries."""
        return [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]

    @property
    def trusted_proxy_list(self) -> list[str]:
        """Return parsed, non-empty trusted proxy IP/CIDR entries."""
        return [
            entry.strip()
            for entry in self.security_trusted_proxies.split(",")
            if entry.strip()
        ]

    @property
    def shared_bff_proxy_list(self) -> list[str]:
        """Return parsed, non-empty shared BFF proxy IP/CIDR entries."""
        return [
            entry.strip()
            for entry in self.security_shared_bff_proxies.split(",")
            if entry.strip()
        ]

    @property
    def is_docs_enabled(self) -> bool:
        """Return True when interactive OpenAPI documentation endpoints should be served."""
        if self.docs_enabled is not None:
            return self.docs_enabled
        return self.env != "production"

    @property
    def is_refresh_cookie_secure(self) -> bool:
        """Return True when auth cookies must carry the Secure attribute."""
        if self.auth_refresh_cookie_secure is not None:
            return self.auth_refresh_cookie_secure
        return self.env in {"production", "staging"}

    @property
    def is_database_configured(self) -> bool:
        """Return True when a non-empty database URL is provided."""
        return self.database_url is not None and bool(self.database_url.get_secret_value().strip())

    @property
    def is_qdrant_configured(self) -> bool:
        """Return True when a non-empty Qdrant URL is provided."""
        return self.qdrant_url is not None and bool(self.qdrant_url.strip())

    @property
    def is_embedding_configured(self) -> bool:
        """Return True when an embedding provider is explicitly enabled."""
        return self.embedding_provider != "none"

    @property
    def resolved_embedding_model(self) -> str:
        """Return the effective server-configured embedding model identifier."""
        if self.embedding_model and self.embedding_model.strip():
            return self.embedding_model.strip()
        if self.embedding_provider == "gemini":
            return "gemini-embedding-001"
        return "nexa-mock-embed-v1"

    @property
    def is_inference_configured(self) -> bool:
        """Return True when an AI inference provider is explicitly enabled."""
        return self.inference_provider != "none"

    @property
    def resolved_inference_model(self) -> str:
        """Return the effective server-configured model name for the selected provider."""
        if self.inference_default_model and self.inference_default_model.strip():
            return self.inference_default_model.strip()
        if self.inference_provider == "gemini":
            return "gemini-3.5-flash-lite"
        return "nexa-mock-v1"

    @property
    def allowed_inference_model_set(self) -> frozenset[str]:
        """Return the server-enforced allowlist of models permitted for system agents."""
        models = {
            entry.strip()
            for entry in self.inference_allowed_models.split(",")
            if entry.strip()
        }
        models.add(self.resolved_inference_model)
        return frozenset(models)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings instance."""
    return Settings()
