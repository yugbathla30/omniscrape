"""All configuration comes from environment variables with the OMNI_ prefix (or a .env file)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

CsvList = Annotated[list[str], NoDecode]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OMNI_", env_file=(".env", "../.env"), env_file_encoding="utf-8", extra="ignore"
    )

    environment: Literal["development", "test", "production"] = "development"

    # Services
    database_url: str = "postgresql+psycopg://omniscrape:omniscrape@localhost:5432/omniscrape"
    redis_url: str = "redis://localhost:6379/0"
    storage_dir: Path = Path("./storage")

    # Security. The secret key signs sessions and encrypts stored credentials.
    secret_key: SecretStr = SecretStr("")
    session_ttl_hours: int = Field(24, ge=1, le=720)
    allow_registration: bool = False  # the first account can always be created
    cookie_secure: bool = False  # set to true behind HTTPS
    cors_origins: CsvList = ["http://localhost:5173", "http://localhost:8080"]

    # Politeness and safety. User jobs can be stricter than these, never looser.
    user_agent: str = "OmniscrapeBot/0.1 (+https://example.com/bot)"
    robots_override_domains: CsvList = []  # only domains you own or have written permission for
    # Hosts that exist to serve programs under published API documentation. robots.txt is about crawling pages, so it isn't consulted here.
    documented_api_hosts: CsvList = [
        "data.sec.gov",
        "api.stlouisfed.org",
        "api.fiscaldata.treasury.gov",
        "api.coingecko.com",
        "data-api.binance.vision",
        "api.exchange.coinbase.com",
        "api.finra.org",
        "api.crunchbase.com",
    ]
    ssrf_allow_hosts: CsvList = []  # host or host:port entries exempt from the private network block, for tests
    allowed_ports: Annotated[list[int], NoDecode] = [80, 443, 8080, 8443]
    min_crawl_delay_seconds: float = Field(0.25, ge=0)
    max_domain_concurrency: int = Field(8, ge=1)
    request_timeout_seconds: float = Field(30, gt=0)
    max_retries: int = Field(3, ge=0, le=10)
    max_redirects: int = Field(8, ge=0, le=20)
    max_page_bytes: int = 10 * 1024 * 1024
    max_document_bytes: int = 50 * 1024 * 1024

    # Job ceilings
    max_pages_per_job: int = Field(10_000, ge=1)
    max_depth: int = Field(20, ge=0)
    max_job_seconds: int = 6 * 3600

    # Workers
    worker_slots: int = Field(8, ge=1)  # bots one worker container runs at the same time
    bot_memory_limit_mb: int = Field(1024, ge=128)
    browser_memory_limit_mb: int = Field(3072, ge=256)
    bot_idle_exit_seconds: float = 4.0  # an idle bot leaves after this when another one waits for its slot
    bot_idle_max_seconds: float = 30.0  # and after this in any case
    bot_heartbeat_seconds: float = 1.0
    bot_stale_seconds: float = 30.0
    bot_max_restarts: int = 3
    target_lease_seconds: float = 180.0
    target_max_attempts: int = 3
    stop_grace_seconds: float = 10.0
    scheduler_interval_seconds: float = 1.0

    # Browser
    browser_executable: str | None = None  # defaults to Playwright's own Chromium
    browser_sandbox: bool = True  # containers without user namespaces need false
    max_scrolls: int = Field(25, ge=0, le=200)

    # Language model. "none" keeps everything on built-in rules.
    llm_provider: str = "none"
    llm_model: str = ""
    llm_base_url: str | None = None
    llm_api_key: SecretStr = SecretStr("")
    llm_timeout_seconds: float = 60
    llm_max_calls_per_job: int = 50
    llm_max_input_chars: int = 48_000

    # Exports
    export_postgres_url: SecretStr = SecretStr("")

    log_level: str = "INFO"
    log_json: bool = False

    @field_validator(
        "cors_origins",
        "robots_override_domains",
        "documented_api_hosts",
        "ssrf_allow_hosts",
        "allowed_ports",
        mode="before",
    )
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator("browser_executable", "llm_base_url", mode="before")
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        return None if value == "" else value

    @model_validator(mode="after")
    def _check_secret(self) -> Settings:
        if len(self.secret_key.get_secret_value()) < 32:
            raise ValueError(
                "OMNI_SECRET_KEY must be set to at least 32 random characters. `make env` writes one for you."
            )
        if self.environment == "production" and self.ssrf_allow_hosts:
            raise ValueError("OMNI_SSRF_ALLOW_HOSTS is for tests. Remove it in production.")
        return self

    def for_identity(self, identity: str) -> Settings:
        """These settings with another User-Agent, for a job that says who is asking."""
        return self.model_copy(update={"user_agent": identity}) if identity else self

    @property
    def llm_enabled(self) -> bool:
        return self.llm_provider not in ("", "none") and bool(self.llm_model)


@lru_cache
def get_settings() -> Settings:
    return Settings()
