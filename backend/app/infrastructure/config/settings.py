"""Application settings loaded from environment variables and local env files."""

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_core import PydanticUseDefault
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[3]
REPOSITORY_ROOT = BACKEND_ROOT.parent
logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    """Runtime configuration for the Apsor Archive API."""

    model_config = SettingsConfigDict(
        env_prefix="APSOR_",
        env_file=(
            ".env",
            "../.env",
            ".secrets/deepseek.env",
            "../.secrets/deepseek.env",
            ".secrets/anthropic.env",
            "../.secrets/anthropic.env",
            ".secrets/openai.env",
            "../.secrets/openai.env",
            ".secrets/gemini.env",
            "../.secrets/gemini.env",
            ".secrets/mistral.env",
            "../.secrets/mistral.env",
            ".secrets/zai.env",
            "../.secrets/zai.env",
            ".secrets/r2.env",
            "../.secrets/r2.env",
            ".secrets/s3.env",
            "../.secrets/s3.env",
            ".secrets/exa.env",
            "../.secrets/exa.env",
        ),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_name: str = "Apsor Archive"
    version: str = "0.1.0"
    environment: str = "local"
    debug: bool = False

    database_url: str = "postgresql+psycopg://apsor:apsor@127.0.0.1:55432/apsor_archive"
    # A connection straight to PostgreSQL, bypassing a transaction-mode pooler
    # such as PgBouncer. Startup migrations and the HNSW index maintenance hold
    # session-level advisory locks and settings, which a transaction pooler
    # cannot carry, so they always use it. Empty means ``database_url``.
    database_direct_url: str | None = None
    # Each process's (API and worker) connection pool to ``database_url``:
    # connections kept open, extra ones opened under load, and how long a
    # request waits for a free one before it fails. The defaults fit a direct
    # PostgreSQL connection (max_connections 50); behind PgBouncer they can
    # grow (docs/deployment.md, "Concurrency on one host").
    database_pool_size: int = Field(default=5, ge=1, le=200)
    database_max_overflow: int = Field(default=10, ge=0, le=200)
    database_pool_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    data_dir: Path = BACKEND_ROOT / "data"
    static_dir: Path = REPOSITORY_ROOT / "frontend" / "dist"
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://127.0.0.1:5173", "http://localhost:5173"]
    )

    cache_url: str = "redis://127.0.0.1:56379/0"
    cache_ttl_seconds: int = 120

    # Storage. ``local`` keeps original bytes under ``data_dir``; ``r2`` writes
    # new originals to a private Cloudflare R2 bucket; ``s3`` writes to any
    # S3-compatible bucket (the bundled RustFS service, AWS S3, MinIO, ...).
    # ``rustfs`` is an alias for ``s3``. ``auto`` picks ``r2`` when R2 is fully
    # configured, else ``s3`` when S3 is, else ``local``; the production Compose
    # file uses it so an existing R2 deployment keeps working unchanged. Reads
    # always choose the backend persisted on the row, so a staged migration can
    # mix backends.
    storage_backend: Literal["auto", "local", "r2", "s3"] = "local"
    # ``R2_ACCOUNT_ENDPOINT``, ``R2_ACCESS_KEY_ID``, ``R2_SECRET_ACCESS_KEY``,
    # and ``R2_BUCKET`` are the names used by the local, gitignored
    # ``.secrets/r2.env``. Keep the unprefixed aliases so existing deployments
    # do not have to rewrite their secret file.
    r2_endpoint_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "APSOR_R2_ENDPOINT_URL",
            "R2_ENDPOINT_URL",
            "R2_ACCOUNT_ENDPOINT",
        ),
    )
    r2_bucket: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "APSOR_R2_BUCKET",
            "R2_BUCKET",
        ),
    )
    r2_region: str = "auto"
    r2_access_key_id: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "APSOR_R2_ACCESS_KEY_ID",
            "R2_ACCESS_KEY_ID",
        ),
    )
    r2_secret_access_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "APSOR_R2_SECRET_ACCESS_KEY",
            "R2_SECRET_ACCESS_KEY",
        ),
    )
    # Optional key namespace inside the bucket. Database storage keys stay
    # unprefixed; the adapter applies this value transparently. Keep it
    # unchanged after a migration, otherwise existing objects become unreachable.
    r2_prefix: str = ""

    # Generic S3-compatible store. Credentials come from ``.secrets/s3.env``
    # (written by ``./start.sh setup``) and never from container environment
    # variables. ``s3_addressing_style`` is ``path`` for RustFS/MinIO and most
    # self-hosted servers; AWS S3 also accepts ``virtual``.
    # ``s3_create_bucket`` lets the first write create a missing bucket, which
    # the bundled RustFS service needs on a fresh volume.
    s3_endpoint_url: str | None = None
    s3_bucket: str | None = None
    s3_region: str = "us-east-1"
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_prefix: str = ""
    s3_addressing_style: Literal["path", "virtual"] = "path"
    s3_create_bucket: bool = False

    # Only the seed of a fresh ``ingest_config`` row and the fallback while no
    # row exists: root edits the effective per-file upload limit in Settings.
    max_upload_bytes: int = Field(default=100 * 1024 * 1024, ge=1024 * 1024, le=1024 * 1024 * 1024)
    max_text_bytes: int = 2 * 1024 * 1024
    # Every text is cut into 256-character windows (stride 224), so the ceiling
    # must admit the largest text upload: a 2 MiB text file is about 9,400
    # windows.
    max_chunks_per_file: int = 10_000
    vision_max_pages: int = 10
    pdf_text_threshold: int = 80

    # Seeds a fresh installation and remains the fallback when the
    # ``ingest_config`` row is absent. The database value applies to future
    # vision ingests.
    vision_description_language: str = "English"

    # Durable ingestion worker. The dedicated ``apsor-archive worker`` process
    # (``python -m app.worker`` / ``make worker``) owns ingestion. Setting
    # ``ingest_worker_enabled`` makes the API lifespan also run the worker loops
    # as an opt-in single-process development mode; it is off by default so
    # the API never extracts files unless asked to.
    #
    # The remaining values seed the database-backed singleton on a fresh
    # installation; the worker reads the database row and uses these only as a
    # fallback.
    ingest_worker_enabled: bool = False
    # The dedicated worker backfills WebP thumbnails for files that predate
    # them. Disable only to keep a constrained host from reading every original.
    thumbnail_backfill_enabled: bool = True
    # The dedicated worker embeds chunks that were stored without a vector
    # (provider out of credits, unreachable, rejected key, spent allowance) as
    # soon as the provider and the account allow it.
    embedding_backfill_enabled: bool = True
    ingest_poll_seconds: float = 1.0
    ingest_extract_workers: int = 2
    ingest_max_inflight_jobs: int = 2
    ingest_job_stale_seconds: int = 300
    ingest_job_max_attempts: int = 3
    ingest_embedding_batch_size: int = 16
    ingest_embedding_concurrency: int = 6
    ingest_embedding_max_attempts: int = 3
    ingest_embedding_retry_seconds: float = 0.25
    # Contextual retrieval: the durable worker asks the account's auxiliary
    # chat model for a short (at most 100 output tokens) context per file
    # chunk and prepends it to the chunk for embedding and lexical reranking.
    # Applies to new durable ingestions only; existing chunks are filled by
    # ``apsor-archive recontextualize``. Files with more chunks than the limit
    # are indexed without context. Concurrency is shared by every job in the
    # worker process.
    # The agent's one tool, run_code, runs Python in Monty sandboxes (worker
    # subprocesses, a fresh one per run). The program reaches every other tool
    # through search_tools, get_tools, and call_tool; this is search_tools'
    # default ``limit``.
    agent_tool_search_max_results: int = Field(default=10, ge=1, le=30)
    # At most this many programs run at once in this process; a run that
    # finds every sandbox busy for 30 seconds fails and says so.
    agent_code_workers: int = Field(default=4, ge=1, le=64)
    # Per run: seconds of execution (time spent waiting on tools excluded),
    # heap memory, and host function calls.
    agent_code_max_duration_seconds: float = Field(default=30.0, gt=0, le=600)
    agent_code_max_memory_mb: int = Field(default=256, ge=16, le=4_096)
    agent_code_max_tool_calls: int = Field(default=100, ge=1, le=1_000)
    # The longest program, in characters (100,000 is about 1,000 lines).
    agent_code_max_chars: int = Field(default=100_000, ge=1_000, le=1_000_000)
    # URL downloads (the agent's download_url tool). The dedicated worker holds
    # the HTTP connection, streams the body into storage, and hands it to an
    # ordinary ingest job. A download is also capped by the effective
    # upload limit (``ingest_config.max_upload_bytes``), because the ingest job
    # refuses anything larger.
    url_download_max_bytes: int = Field(default=1024 * 1024 * 1024, ge=1)
    url_download_connect_timeout_seconds: float = Field(default=15.0, gt=0, le=300)
    # The longest silence between two received chunks.
    url_download_read_timeout_seconds: float = Field(default=60.0, gt=0, le=3_600)
    # The whole download, redirects and body included.
    url_download_total_timeout_seconds: float = Field(default=3_600.0, gt=0, le=86_400)
    url_download_max_attempts: int = Field(default=3, ge=1, le=10)
    url_download_poll_seconds: float = Field(default=1.0, gt=0, le=60)
    url_download_concurrency: int = Field(default=2, ge=1, le=16)
    # Agent wake-ups: when background work the agent started (a download_url
    # download) finishes, the worker's dispatcher appends the result to the
    # conversation and runs the agent headless so it can continue on its own.
    # Off: download_url records no wake-up interest and no dispatcher runs.
    agent_wakeup_enabled: bool = True
    # The fan-in barrier waits for every download one run started at most
    # ``url_download_total_timeout_seconds`` plus this margin (for indexing),
    # then delivers what finished and marks the rest as timed out.
    agent_wakeup_barrier_margin_seconds: float = Field(default=900.0, ge=0, le=86_400)
    # How often the dispatcher looks for due wake-ups, and how long a wake-up
    # waits before it looks again while the conversation has an active run.
    agent_wakeup_poll_seconds: float = Field(default=2.0, gt=0, le=60)
    agent_wakeup_retry_seconds: float = Field(default=5.0, gt=0, le=3_600)
    # Daily schedules: the worker's dispatcher fires due schedules into their
    # conversations as headless runs. ``retry`` is the wait while the
    # schedule's conversation still has a running run.
    agent_schedule_enabled: bool = True
    agent_schedule_poll_seconds: float = Field(default=2.0, gt=0, le=60)
    agent_schedule_retry_seconds: float = Field(default=15.0, gt=0, le=3_600)
    # Headless agent runs (wake-ups) execute in the worker under a lease that
    # the executor renews; a run whose lease runs out fails as interrupted.
    agent_headless_lease_seconds: float = Field(default=60.0, ge=5, le=3_600)
    agent_headless_concurrency: int = Field(default=4, ge=1, le=32)
    contextual_retrieval_enabled: bool = True
    contextual_retrieval_max_chunks: int = Field(default=2_000, ge=0)
    contextual_retrieval_concurrency: int = Field(default=4, ge=1, le=32)
    contextual_retrieval_max_attempts: int = Field(default=3, ge=1, le=10)
    contextual_retrieval_retry_seconds: float = Field(default=1.0, ge=0.0, le=60.0)

    # RabbitMQ wake-up dispatch for durable ingestion. PostgreSQL
    # ``file_ingest_job`` remains the authoritative ledger; the broker only
    # reduces the latency between enqueue and a worker claim. When disabled, the
    # worker polls the database exactly as before.
    # Import the shipped librarian lore as global story memories at startup
    # when none exist yet (a fresh install). Turned off only by the test suite.
    story_memory_seed_enabled: bool = True
    # Add an active embedding row for the bundled local model service
    # (``http://embedding:8000/v1``) at startup when no embedding row is active
    # and none points at that service yet. The external-embedding Compose
    # override and the test suite turn it off.
    embedding_seed_enabled: bool = True
    rabbitmq_enabled: bool = False
    rabbitmq_url: SecretStr | None = None
    rabbitmq_ingest_exchange: str = "apsor.ingest"
    rabbitmq_ingest_queue: str = "apsor.ingest.jobs"
    rabbitmq_ingest_retry_queue: str = "apsor.ingest.jobs.retry"
    rabbitmq_connect_timeout_seconds: float = 5.0
    # A publish must never hold up the upload response. The wake-up is
    # best-effort; the durable row is already queued for polling.
    rabbitmq_publish_timeout_seconds: float = 1.0
    rabbitmq_retry_ttl_ms: int = 30_000
    rabbitmq_max_dispatch_retries: int = 20

    # Cosine candidates per search; BM25 reranks them in memory.
    # The candidate pool of every search kind (files, memories, summaries,
    # history). It is also the upper bound of every result count.
    search_candidate_limit: int = Field(default=256, ge=1)
    # Threads of the bounded pool each process (API and worker) runs pure-CPU
    # work on, off the event loop: search reranks and the agent's transcript
    # decode. Defaults to min(2, CPUs): the work holds the GIL, so more threads
    # only take more turns away from the event loop.
    cpu_workers: int = Field(default_factory=lambda: min(2, os.cpu_count() or 1), ge=1, le=64)
    # The event-loop lag monitor (API only) logs a WARNING when a callback
    # scheduled on the loop runs at least this late; 0 turns it off.
    event_loop_lag_warn_ms: int = Field(default=100, ge=0)
    timeline_max_day_range: int = 366

    # Models are chosen only in Settings (the provider rows). The environment
    # supplies API keys alone: ``embedding_api_key`` is used by an embedding
    # row that stores no key of its own.
    embedding_api_key: SecretStr | None = None
    embedding_timeout_seconds: float = 30.0

    deepseek_api_key: SecretStr | None = None
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_timeout_seconds: float = 60.0
    # Small extraction/summary completions keep a tight cap. Agent chat has no
    # deployment cap: a call sends the endpoint's explicit cap, else the model
    # catalog's maximum output, else (unknown model) omits max_tokens.
    deepseek_max_tokens: int = 1800
    deepseek_temperature: float = 0.2

    # Anthropic Messages API. The key can live in ``.secrets/anthropic.env`` as
    # ``ANTHROPIC_API_KEY`` (or the prefixed name); a key stored on an active
    # provider row wins. ``anthropic_max_tokens`` is the shared background
    # text/JSON cap; agent chat sends the chat row's ``max_output_tokens``, else
    # the model catalog's maximum output, else 128,000 for an unknown model.
    anthropic_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ANTHROPIC_API_KEY", "APSOR_ANTHROPIC_API_KEY"),
    )
    anthropic_base_url: str = "https://api.anthropic.com"
    anthropic_timeout_seconds: float = 120.0
    anthropic_max_tokens: int = 2000
    anthropic_version: str = "2026-10-21"

    # OpenAI's own API (chat provider kind ``openai``), served by the official
    # ``openai`` SDK. The deployment key can live in ``.secrets/openai.env`` as
    # ``APSOR_OPENAI_API_KEY`` (or ``OPENAI_API_KEY``); a key stored on the
    # endpoint row wins, and only an ``openai`` row ever receives it.
    # ``openai_max_tokens`` is the shared background text/JSON cap, sent as
    # ``max_completion_tokens``; it includes the reasoning tokens.
    openai_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENAI_API_KEY", "APSOR_OPENAI_API_KEY"),
    )
    openai_base_url: str = "https://api.openai.com/v1"
    openai_timeout_seconds: float = 120.0
    openai_max_tokens: int = 4000

    # The Gemini API (chat provider kind ``gemini``), served by the official
    # ``google-genai`` SDK. The deployment key can live in
    # ``.secrets/gemini.env`` as ``GEMINI_API_KEY`` (or the prefixed name); a key
    # stored on the endpoint row wins, and only a ``gemini`` row receives it.
    # ``gemini_max_tokens`` is the shared background text/JSON cap; Gemini
    # counts thinking against it.
    gemini_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("GEMINI_API_KEY", "APSOR_GEMINI_API_KEY"),
    )
    gemini_base_url: str = "https://generativelanguage.googleapis.com"
    gemini_timeout_seconds: float = 120.0
    gemini_max_tokens: int = 4000

    # Mistral (chat provider kind ``mistral``), served by the official
    # ``mistralai`` SDK. The deployment key can live in ``.secrets/mistral.env``
    # as ``MISTRAL_API_KEY`` (or the prefixed name); a key stored on the
    # endpoint row wins, and only a ``mistral`` row receives it.
    # ``mistral_max_tokens`` is the shared background text/JSON cap.
    mistral_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("MISTRAL_API_KEY", "APSOR_MISTRAL_API_KEY"),
    )
    mistral_base_url: str = "https://api.mistral.ai"
    mistral_timeout_seconds: float = 120.0
    mistral_max_tokens: int = 4000

    # Z.ai GLM (chat provider kind ``zai``), served by the official ``zai-sdk``.
    # The deployment key can live in ``.secrets/zai.env`` as ``ZAI_API_KEY`` (or
    # the prefixed name); a key stored on the endpoint row wins, and only a
    # ``zai`` row receives it. The default base URL is the international API;
    # an endpoint row may name the mainland China one
    # (``https://open.bigmodel.cn/api/paas/v4``). ``zai_max_tokens`` is the
    # shared background text/JSON cap; GLM counts thinking against it.
    zai_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ZAI_API_KEY", "APSOR_ZAI_API_KEY"),
    )
    zai_base_url: str = "https://api.z.ai/api/paas/v4"
    zai_timeout_seconds: float = 120.0
    zai_max_tokens: int = 4000
    # Connection probes are interactive, so they use their own short timeout
    # instead of the regular chat timeout.
    chat_probe_timeout_seconds: float = 20.0

    # Tavily is the environment fallback for the two independent web
    # capabilities.  A database row always wins; when neither capability has an
    # active row, both resolve to TAVILY_API_KEY as specified by the plan.
    tavily_api_key: SecretStr | None = None
    tavily_base_url: str = "https://api.tavily.com"
    # Advanced extraction handles JS-heavy pages, tables, and embedded content
    # more reliably. It costs two credits per five successful extractions and
    # has a longer provider timeout.
    tavily_extract_depth: Literal["basic", "advanced"] = "advanced"
    # Exa is a separate search/fetch provider. The key can live in
    # ``.secrets/exa.env`` as ``EXA_API_KEY`` or in the encrypted provider row.
    exa_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("EXA_API_KEY", "APSOR_EXA_API_KEY"),
    )
    exa_base_url: str = "https://api.exa.ai"
    web_search_timeout_seconds: float = 25.0
    # The provider's advanced extraction may use up to 30 seconds; keep the
    # HTTP client above that so it does not time out while Tavily is finishing.
    web_fetch_timeout_seconds: float = 45.0
    web_search_cache_ttl_seconds: int = 900
    web_fetch_cache_ttl_seconds: int = 3600
    web_fetch_max_chars: int = 20_000

    # Master key for encrypting API keys stored in the database. When unset, a
    # 0600 key file is created under the data directory.
    secret_key: SecretStr | None = None

    ai_summary_enabled: bool = True
    auto_summary_threshold: int = 10
    summary_min_memories: int = 2

    run_migrations: bool = True
    timezone: str = "Asia/Taipei"
    gzip_minimum_size: int = 500

    # Cookie session for the single owner account.
    session_ttl_hours: int = 24 * 30
    cookie_name: str = "apsor_session"
    cookie_secure: bool = False
    login_attempt_limit: int = 10
    login_window_minutes: int = 5
    # First-run root initialization. When no root account exists at startup,
    # the API (or the worker) creates one named ``root_username`` with a random
    # password, forces a change at first sign-in, and writes the password to
    # ``<data_dir>/initial-root-password`` (mode 0600). Disable it to keep the
    # web setup form as the only way to create root.
    root_auto_init: bool = True
    root_username: str = "root"

    @field_validator(
        "cpu_workers",
        "event_loop_lag_warn_ms",
        "database_pool_size",
        "database_max_overflow",
        "database_pool_timeout_seconds",
        mode="before",
    )
    @classmethod
    def _empty_means_default(cls, value: object) -> object:
        """An empty value (Compose passes ``${VAR:-}``) keeps the default."""
        if isinstance(value, str) and not value.strip():
            raise PydanticUseDefault()
        return value

    @field_validator("storage_backend", mode="before")
    @classmethod
    def _normalize_storage_backend(cls, value: object) -> object:
        """Accept ``rustfs`` (and any letter case) as a name for ``s3``."""
        if isinstance(value, str):
            candidate = value.strip().lower()
            return "s3" if candidate == "rustfs" else candidate
        return value

    @property
    def direct_database_url(self) -> str:
        """The URL for session-level work; ``database_url`` unless set."""
        return (self.database_direct_url or "").strip() or self.database_url

    @property
    def resolved_storage_backend(self) -> Literal["local", "r2", "s3"]:
        """Concrete backend for new writes after resolving ``auto``."""
        if self.storage_backend != "auto":
            return self.storage_backend
        if self.r2_configured:
            return "r2"
        if self.s3_configured:
            return "s3"
        return "local"

    @property
    def s3_configured(self) -> bool:
        """Whether every non-secret and secret S3 setting is present."""
        return not self.s3_missing_settings

    @property
    def s3_missing_settings(self) -> list[str]:
        """Return missing setting names only; never include values."""
        missing: list[str] = []
        if not (self.s3_endpoint_url or "").strip():
            missing.append("s3_endpoint_url")
        if not (self.s3_bucket or "").strip():
            missing.append("s3_bucket")
        if not self._has_secret(self.s3_access_key_id):
            missing.append("s3_access_key_id")
        if not self._has_secret(self.s3_secret_access_key):
            missing.append("s3_secret_access_key")
        return missing

    @property
    def r2_configured(self) -> bool:
        """Whether every non-secret and secret R2 setting is present."""
        return not self.r2_missing_settings

    @property
    def r2_missing_settings(self) -> list[str]:
        """Return missing setting names only; never include values."""
        missing: list[str] = []
        if not (self.r2_endpoint_url or "").strip():
            missing.append("r2_endpoint_url")
        if not (self.r2_bucket or "").strip():
            missing.append("r2_bucket")
        if not self._has_secret(self.r2_access_key_id):
            missing.append("r2_access_key_id")
        if not self._has_secret(self.r2_secret_access_key):
            missing.append("r2_secret_access_key")
        return missing

    @staticmethod
    def _has_secret(value: SecretStr | None) -> bool:
        return value is not None and bool(value.get_secret_value().strip())


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance.

    A mounted secret file can be present but unreadable (for example, a 0600
    bind mount read by a non-root container user). In that case the API still
    starts with AI disabled and logs one clear warning, instead of failing to
    boot with an opaque traceback.
    """
    try:
        return Settings()
    except OSError as exc:
        logger.warning("Could not read an environment file; continuing without it: %s", exc)
        return Settings(_env_file=None)
