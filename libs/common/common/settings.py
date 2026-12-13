"""All runtime configuration, read from environment variables (12-factor config).

Locally the values come from a gitignored `.env` file; in Kubernetes the Vault Agent
injects the secrets into the pod environment. The application never talks to Vault.

Secrets are typed as `SecretStr` so they print as '**********' if a Settings object is
ever logged, and connection URLs are plain properties (not fields) so they are never
included in `model_dump()`.
"""

from __future__ import annotations

import tempfile
from functools import lru_cache
from typing import Literal
from urllib.parse import quote_plus

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # The repo-root .env, also when a process runs from services/<name>/ (e.g.
        # `celery --workdir services/agent_worker`). Later files win. Missing files are
        # ignored, so containers (no .env, real env vars) are unaffected.
        env_file=("../../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- General ---------------------------------------------------------------------
    app_env: Literal["local", "test", "staging", "prod"] = "local"
    service_name: str = "sellorita"
    log_level: str = "INFO"
    log_json: bool = True  # False gives coloured, human-readable logs for local work
    mock_mode: bool = True  # True: no real LLM/news/render calls (CI, local dev)

    # --- PostgreSQL ------------------------------------------------------------------
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "sellorita_db"
    postgres_user: str = "sellorita"
    postgres_password: SecretStr = SecretStr("")
    # Without a timeout, a connect to an unreachable host can hang for minutes, and a
    # readiness probe or a pytest run would hang with it.
    db_connect_timeout_seconds: int = 5

    # --- Redis -----------------------------------------------------------------------
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_password: SecretStr = SecretStr("")
    redis_cache_db: int = 2  # intelligence cache; tests use a separate DB

    # --- MinIO (S3-compatible object storage) ----------------------------------------
    # Presigned URL signatures include the host, so the worker (inside the cluster) and
    # the browser (outside it) need URLs signed for different endpoints.
    minio_internal_endpoint: str = "http://localhost:9000"
    minio_public_endpoint: str = "http://localhost:9000"
    minio_root_user: SecretStr = SecretStr("")
    minio_root_password: SecretStr = SecretStr("")
    minio_bucket: str = "sellorita-media"
    minio_region: str = "us-east-1"
    presigned_url_expiry_seconds: int = 3600

    # --- External APIs ---------------------------------------------------------------
    # LLM access goes through any OpenAI-compatible Chat Completions endpoint. The
    # default is OpenRouter, which fronts many model vendors behind one API and one key,
    # so switching models (or vendors) is a config change, not a code change.
    llm_api_key: SecretStr = SecretStr("")
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_model_fast: str = "nvidia/nemotron-3-ultra-550b-a55b"  # intelligence + copy agents
    llm_model_smart: str = "nvidia/nemotron-3-ultra-550b-a55b"  # director, HTML authoring
    # Nemotron 3 is a reasoning model: it "thinks" before answering, which costs output
    # tokens and latency. Short marketing copy does not need much of it.
    llm_reasoning: Literal["off", "low", "medium", "high"] = "low"
    llm_temperature: float = 0.7
    llm_timeout_seconds: float = 120.0
    llm_max_attempts: int = 3  # per call, for 429/5xx/timeouts (exponential backoff)
    # Pin a prompt version per agent, e.g. PROMPT_VERSIONS='{"copy_tweet": "v1"}'.
    # Agents without an entry use their newest prompts/{agent}/v{N}.md file.
    prompt_versions: dict[str, str] = Field(default_factory=dict)
    news_api_key: SecretStr = SecretStr("")

    # --- Pipeline behaviour ----------------------------------------------------------
    celery_queue: str = "campaigns"
    qa_max_retries: int = 2
    intel_cache_ttl_seconds: int = 43200  # 12 hours
    render_scratch_dir: str = Field(default_factory=tempfile.gettempdir)
    ffmpeg_binary: str = "ffmpeg"
    # Real rendering (MOCK_MODE=false); paths match docker/Dockerfile.worker.
    hyperframes_binary: str = "hyperframes"
    chrome_binary: str = "chrome-headless-shell"  # STATIC_POST screenshots
    gsap_js_path: str = "/opt/vendor/gsap.min.js"
    # "template": the LLM fills the slots of our designed layouts (polished even with a
    # small model); "freeform": the LLM writes the HTML/CSS/GSAP itself.
    visual_mode: Literal["template", "freeform"] = "template"
    # Product cutouts (worker/renderers/photo.py): U^2-Net "silueta" ONNX model, baked
    # into the worker image. A missing file just means no cutouts.
    photo_cutout: bool = True
    cutout_model_path: str = "/opt/models/silueta.onnx"
    # Reels get a generated music bed (worker/renderers/music.py), muxed in by FFmpeg.
    reel_music: bool = True
    # Visual QA (worker/renderers/visual_qa.py): audit each page in Chrome before the
    # render (text off-canvas, overlapping, too small, low contrast) and the output for
    # blank frames; problems go back to the LLM like lint errors.
    visual_qa: bool = True
    # Template-mode posts: also render this many layouts in total (same text, no extra
    # LLM call) so the reviewer can pick one. 1 = only the model's choice.
    post_variants: int = Field(default=3, ge=1, le=4)
    reel_seconds: int = Field(default=10, ge=5, le=60)
    reel_quality: Literal["draft", "standard", "high"] = "standard"
    render_timeout_seconds: int = 300
    # Whole-pipeline budget per campaign (Celery soft time limit; the hard limit is 60s
    # more). Keep it below the worker pod's terminationGracePeriodSeconds (900s).
    task_soft_time_limit_seconds: int = 720
    schedule_check_interval_seconds: int = 900  # Celery Beat: schedule_due_campaigns

    # --- Mock-mode knobs (only used when MOCK_MODE=true) ------------------------------
    mock_reel_seconds: int = 3  # length of the dummy MP4 (real FFmpeg encode)
    # Make the QA critic reject the first N attempts, to demo/test the retry loop and
    # the FAILED path. 0 = always pass; > QA_MAX_RETRIES = campaign ends FAILED.
    mock_qa_failures: int = 0
    # Seconds each would-be LLM call sleeps (creative brief, then tweet/post/reel), so a
    # mock campaign takes about as long as a real one. 0 for tests and local dev; the load
    # test sets it so the queue builds up and KEDA has something to scale on.
    mock_llm_latency_seconds: float = 0.0

    # --- Derived connection URLs -----------------------------------------------------
    @property
    def database_url(self) -> str:
        """Async URL for the API gateway (SQLAlchemy + asyncpg)."""
        return self._postgres_url("postgresql+asyncpg")

    @property
    def database_url_sync(self) -> str:
        """Sync URL for Celery workers and Alembic (SQLAlchemy + psycopg)."""
        return self._postgres_url("postgresql+psycopg")

    @property
    def celery_broker_url(self) -> str:
        return self._redis_url(db=0)

    @property
    def celery_result_backend(self) -> str:
        return self._redis_url(db=1)

    @property
    def redis_cache_url(self) -> str:
        return self._redis_url(db=self.redis_cache_db)

    def _postgres_url(self, driver: str) -> str:
        user = quote_plus(self.postgres_user)
        password = quote_plus(self.postgres_password.get_secret_value())
        return (
            f"{driver}://{user}:{password}@{self.postgres_host}:{self.postgres_port}"
            f"/{self.postgres_db}"
        )

    def _redis_url(self, db: int) -> str:
        password = self.redis_password.get_secret_value()
        auth = f":{quote_plus(password)}@" if password else ""
        return f"redis://{auth}{self.redis_host}:{self.redis_port}/{db}"

    # --- Fail fast on missing configuration -------------------------------------------
    def require(self, *, db: bool = False, storage: bool = False, llm: bool = False) -> None:
        """Raise if a secret this process needs is empty. Each entrypoint asks only for
        what it uses (API: db + storage; worker: db + storage + llm; Beat and the
        migration Job: db), so Vault injects every pod only the secrets it needs, and
        e.g. the API pod never holds the LLM key.

        DB/storage passwords are only enforced in staging/prod (the local stack has dev
        defaults); the LLM key whenever real LLM calls are made (MOCK_MODE=false)."""
        missing: list[str] = []
        if llm and not self.mock_mode and not self.llm_api_key.get_secret_value():
            missing.append("LLM_API_KEY (required when MOCK_MODE=false)")
        if self.app_env in ("staging", "prod"):
            names = (["postgres_password"] if db else []) + (
                ["minio_root_user", "minio_root_password"] if storage else []
            )
            missing += [n.upper() for n in names if not getattr(self, n).get_secret_value()]
        if missing:
            raise MissingConfigError("Missing required configuration: " + ", ".join(missing))


class MissingConfigError(ValueError):
    """A required secret or setting is empty (see `Settings.require`)."""


@lru_cache
def get_settings() -> Settings:
    """Settings are read once per process and then reused."""
    return Settings()
