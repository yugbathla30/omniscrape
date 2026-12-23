"""PostgreSQL schema. Counters on jobs and bots are caches of the rows below them, kept for fast dashboards."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from omniscrape.db.base import Base, Timestamps, UuidPk, utcnow
from omniscrape.enums import (
    BotStatus,
    DesiredState,
    ExportStatus,
    JobStatus,
    RecordStatus,
    TargetStatus,
    UserRole,
)

Json = dict[str, Any]


def fk(target: str, *, ondelete: str = "CASCADE", **kwargs: Any) -> Mapped[Any]:
    return mapped_column(ForeignKey(target, ondelete=ondelete), **kwargs)


class User(UuidPk, Timestamps, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(120), default="")
    role: Mapped[str] = mapped_column(String(20), default=UserRole.MEMBER)
    is_active: Mapped[bool] = mapped_column(default=True)
    token_version: Mapped[int] = mapped_column(default=0)  # bump to sign out every session
    last_login_at: Mapped[datetime | None]


class ScrapingProject(UuidPk, Timestamps, Base):
    __tablename__ = "scraping_projects"
    __table_args__ = (UniqueConstraint("owner_id", "name"),)

    owner_id: Mapped[uuid.UUID] = fk("users.id")
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")


class ExtractionSchema(UuidPk, Timestamps, Base):
    __tablename__ = "extraction_schemas"
    __table_args__ = (UniqueConstraint("owner_id", "name"),)

    owner_id: Mapped[uuid.UUID] = fk("users.id")
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    definition: Mapped[Json] = mapped_column(JSONB)  # contracts.SchemaSpec


class Credential(UuidPk, Timestamps, Base):
    """API credentials for sites the user is authorized to access. The secret is encrypted at rest."""

    __tablename__ = "credentials"
    __table_args__ = (UniqueConstraint("owner_id", "name"),)

    owner_id: Mapped[uuid.UUID] = fk("users.id")
    name: Mapped[str] = mapped_column(String(120))
    domain: Mapped[str] = mapped_column(String(255))
    scheme: Mapped[str] = mapped_column(String(20))
    header_name: Mapped[str] = mapped_column(String(120), default="Authorization")
    secret_encrypted: Mapped[bytes] = mapped_column(LargeBinary)
    last_used_at: Mapped[datetime | None]


class ScrapingJob(UuidPk, Timestamps, Base):
    __tablename__ = "scraping_jobs"
    __table_args__ = (
        Index(None, "owner_id", "created_at"),
        Index(
            "ix_scraping_jobs_active",
            "status",
            postgresql_where=text("status not in ('completed','failed','stopped')"),
        ),
        CheckConstraint("priority between 0 and 9", name="priority_range"),
    )

    owner_id: Mapped[uuid.UUID] = fk("users.id")
    project_id: Mapped[uuid.UUID] = fk("scraping_projects.id", index=True)
    schema_id: Mapped[uuid.UUID | None] = fk("extraction_schemas.id", ondelete="SET NULL")
    name: Mapped[str] = mapped_column(String(200))
    instruction: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default=JobStatus.QUEUED)
    desired_state: Mapped[str] = mapped_column(String(10), default=DesiredState.RUN)
    priority: Mapped[int] = mapped_column(default=5)  # 0 is most urgent
    config: Mapped[Json] = mapped_column(JSONB)  # contracts.JobConfig
    plan: Mapped[Json | None] = mapped_column(JSONB)  # contracts.ExtractionPlan
    pages_crawled: Mapped[int] = mapped_column(default=0)
    records_extracted: Mapped[int] = mapped_column(default=0)
    failed_requests: Mapped[int] = mapped_column(default=0)
    bytes_downloaded: Mapped[int] = mapped_column(BigInteger, default=0)
    error_class: Mapped[str | None] = mapped_column(String(40))
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    bots: Mapped[list[Bot]] = relationship(
        back_populates="job", cascade="all, delete-orphan", passive_deletes=True
    )


class Bot(UuidPk, Timestamps, Base):
    __tablename__ = "bots"
    __table_args__ = (Index(None, "job_id", "status"), Index(None, "status", "heartbeat_at"))

    job_id: Mapped[uuid.UUID] = fk("scraping_jobs.id")
    bot_type: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    assigned_domain: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(20), default=BotStatus.QUEUED)
    desired_state: Mapped[str] = mapped_column(String(10), default=DesiredState.RUN)
    current_task: Mapped[str] = mapped_column(Text, default="")
    config: Mapped[Json] = mapped_column(JSONB, default=dict)
    pages_processed: Mapped[int] = mapped_column(default=0)
    records_extracted: Mapped[int] = mapped_column(default=0)
    errors_count: Mapped[int] = mapped_column(default=0)
    bytes_downloaded: Mapped[int] = mapped_column(BigInteger, default=0)
    active_seconds: Mapped[float] = mapped_column(default=0.0)
    cpu_percent: Mapped[float] = mapped_column(default=0.0)
    memory_mb: Mapped[float] = mapped_column(default=0.0)
    # Ownership. run_token fences off a bot process that was replaced after a crash.
    worker_id: Mapped[str | None] = mapped_column(String(160))
    run_token: Mapped[uuid.UUID | None]
    heartbeat_at: Mapped[datetime | None]
    restarts: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    job: Mapped[ScrapingJob] = relationship(back_populates="bots")


class BotAssignment(UuidPk, Timestamps, Base):
    __tablename__ = "bot_assignments"
    __table_args__ = (Index(None, "job_id"), Index(None, "bot_id"))

    bot_id: Mapped[uuid.UUID] = fk("bots.id")
    job_id: Mapped[uuid.UUID] = fk("scraping_jobs.id")
    domain: Mapped[str] = mapped_column(String(255))
    task: Mapped[str] = mapped_column(Text)
    target_kinds: Mapped[list[str]] = mapped_column(ARRAY(String(40)), default=list)
    completed_at: Mapped[datetime | None]


class CrawlTarget(UuidPk, Timestamps, Base):
    """The job's frontier: one row per URL and kind of work. Bots lease rows, so a crash loses nothing."""

    __tablename__ = "crawl_targets"
    __table_args__ = (
        UniqueConstraint("job_id", "kind", "url_hash"),
        Index(
            "ix_crawl_targets_claim",
            "job_id",
            "kind",
            text("priority desc"),
            "created_at",
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_crawl_targets_lease", "lease_expires_at", postgresql_where=text("status = 'leased'")),
        Index(None, "job_id", "status"),
        Index(None, "bot_id"),
        Index("ix_crawl_targets_used", "job_id", postgresql_where=text("metered and attempts > 0")),
        Index("ix_crawl_targets_page_id", "page_id", postgresql_where=text("page_id is not null")),
    )

    job_id: Mapped[uuid.UUID] = fk("scraping_jobs.id")
    kind: Mapped[str] = mapped_column(String(40))
    url: Mapped[str] = mapped_column(Text)
    url_hash: Mapped[str] = mapped_column(String(32))
    domain: Mapped[str] = mapped_column(
        String(255), default=""
    )  # registrable domain, so each start domain can have its own bot
    depth: Mapped[int] = mapped_column(default=0)
    priority: Mapped[int] = mapped_column(default=0)
    metered: Mapped[bool] = mapped_column(default=True)  # costs one page of the job's page limit
    status: Mapped[str] = mapped_column(String(20), default=TargetStatus.PENDING)
    attempts: Mapped[int] = mapped_column(default=0)
    page_id: Mapped[uuid.UUID | None] = fk(
        "crawled_pages.id", ondelete="SET NULL"
    )  # page to work on, or page that linked here
    bot_id: Mapped[uuid.UUID | None] = fk("bots.id", ondelete="SET NULL")
    lease_expires_at: Mapped[datetime | None]
    not_before: Mapped[datetime | None]
    error_class: Mapped[str | None] = mapped_column(String(40))
    error: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[Json] = mapped_column(JSONB, default=dict)


class CrawledPage(UuidPk, Base):
    __tablename__ = "crawled_pages"
    __table_args__ = (
        Index(None, "job_id", "fetched_at"),
        Index(None, "job_id", "url_hash"),
        Index(None, "job_id", "content_hash"),
        Index(None, "url_hash", "fetched_at"),
        Index(None, "bot_id"),
        Index(
            "ix_crawled_pages_duplicate_of", "duplicate_of", postgresql_where=text("duplicate_of is not null")
        ),
    )

    job_id: Mapped[uuid.UUID] = fk("scraping_jobs.id")
    bot_id: Mapped[uuid.UUID | None] = fk("bots.id", ondelete="SET NULL")
    url: Mapped[str] = mapped_column(Text)
    final_url: Mapped[str] = mapped_column(Text)
    canonical_url: Mapped[str | None] = mapped_column(Text)
    url_hash: Mapped[str] = mapped_column(String(32))
    depth: Mapped[int] = mapped_column(default=0)
    status_code: Mapped[int | None]
    content_type: Mapped[str] = mapped_column(String(255), default="")
    content_length: Mapped[int] = mapped_column(BigInteger, default=0)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    simhash: Mapped[int | None] = mapped_column(BigInteger)  # signed view of the 64-bit simhash
    etag: Mapped[str | None] = mapped_column(Text)
    last_modified: Mapped[str | None] = mapped_column(String(80))
    change_status: Mapped[str] = mapped_column(String(20), default="new")  # new, changed, unchanged
    method: Mapped[str] = mapped_column(String(20), default="http")  # http, browser
    title: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    internal_links: Mapped[int] = mapped_column(default=0)
    external_links: Mapped[int] = mapped_column(default=0)
    headers: Mapped[Json] = mapped_column(JSONB, default=dict)
    page_metadata: Mapped[Json] = mapped_column("metadata", JSONB, default=dict)
    blob_key: Mapped[str | None] = mapped_column(String(200))
    elapsed_ms: Mapped[int] = mapped_column(default=0)
    duplicate_of: Mapped[uuid.UUID | None] = fk("crawled_pages.id", ondelete="SET NULL")
    fetched_at: Mapped[datetime] = mapped_column(default=utcnow, server_default=text("now()"))


class ExtractedRecord(UuidPk, Timestamps, Base):
    __tablename__ = "extracted_records"
    __table_args__ = (
        Index(None, "job_id", "record_type", "created_at"),
        Index(None, "job_id", "status"),
        Index(None, "job_id", "fingerprint"),
        Index(
            "ix_extracted_records_duplicate_of",
            "duplicate_of",
            postgresql_where=text("duplicate_of is not null"),
        ),  # deletes check it per row
        Index("ix_extracted_records_dedupe_keys", "dedupe_keys", postgresql_using="gin"),
        Index(
            "ix_extracted_records_data",
            "data",
            postgresql_using="gin",
            postgresql_ops={"data": "jsonb_path_ops"},
        ),
    )

    job_id: Mapped[uuid.UUID] = fk("scraping_jobs.id")
    bot_id: Mapped[uuid.UUID | None] = fk("bots.id", ondelete="SET NULL", index=True)
    page_id: Mapped[uuid.UUID | None] = fk("crawled_pages.id", ondelete="SET NULL", index=True)
    schema_id: Mapped[uuid.UUID | None] = fk("extraction_schemas.id", ondelete="SET NULL")
    record_type: Mapped[str] = mapped_column(String(63))
    source_url: Mapped[str] = mapped_column(Text)
    data: Mapped[Json] = mapped_column(JSONB)  # normalized once validated
    raw_data: Mapped[Json | None] = mapped_column(
        JSONB
    )  # as extracted, kept when normalization changed something
    method: Mapped[str] = mapped_column(String(40))
    confidence: Mapped[float] = mapped_column(default=0.5)
    is_detail: Mapped[bool] = mapped_column(default=False)
    fingerprint: Mapped[str] = mapped_column(String(32))  # hash of record_type + data
    dedupe_keys: Mapped[list[str]] = mapped_column(ARRAY(String(80)), default=list)
    status: Mapped[str] = mapped_column(String(20), default=RecordStatus.RAW)
    duplicate_of: Mapped[uuid.UUID | None] = fk("extracted_records.id", ondelete="SET NULL")
    issues: Mapped[list[Any]] = mapped_column(JSONB, default=list)  # [{field, code, message}]


class JobLog(UuidPk, Base):
    __tablename__ = "job_logs"
    __table_args__ = (Index(None, "job_id", "seq"), Index(None, "bot_id", "seq"))

    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), unique=True)
    job_id: Mapped[uuid.UUID] = fk("scraping_jobs.id")
    bot_id: Mapped[uuid.UUID | None] = fk("bots.id")
    level: Mapped[str] = mapped_column(String(10))  # debug, info, success, warning, error
    event: Mapped[str] = mapped_column(
        String(40)
    )  # bot.started, page.fetched, record.saved, request.retry ...
    message: Mapped[str] = mapped_column(Text)
    context: Mapped[Json] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, server_default=text("now()"))


class BotMetric(UuidPk, Base):
    __tablename__ = "bot_metrics"
    __table_args__ = (Index(None, "bot_id", "sampled_at"), Index(None, "job_id", "sampled_at"))

    bot_id: Mapped[uuid.UUID] = fk("bots.id")
    job_id: Mapped[uuid.UUID] = fk("scraping_jobs.id")
    pages: Mapped[int] = mapped_column(default=0)
    records: Mapped[int] = mapped_column(default=0)
    errors: Mapped[int] = mapped_column(default=0)
    bytes_downloaded: Mapped[int] = mapped_column(BigInteger, default=0)
    cpu_percent: Mapped[float] = mapped_column(default=0.0)
    memory_mb: Mapped[float] = mapped_column(default=0.0)
    sampled_at: Mapped[datetime] = mapped_column(default=utcnow, server_default=text("now()"))


class ExportJob(UuidPk, Timestamps, Base):
    __tablename__ = "export_jobs"
    __table_args__ = (Index(None, "owner_id", "created_at"), Index(None, "job_id"))

    owner_id: Mapped[uuid.UUID] = fk("users.id")
    job_id: Mapped[uuid.UUID] = fk("scraping_jobs.id")
    format: Mapped[str] = mapped_column(String(20))
    options: Mapped[Json] = mapped_column(JSONB, default=dict)  # schemas.ExportOptions
    status: Mapped[str] = mapped_column(String(20), default=ExportStatus.QUEUED)
    record_count: Mapped[int] = mapped_column(default=0)
    file_name: Mapped[str | None] = mapped_column(String(255))
    file_key: Mapped[str | None] = mapped_column(String(255))
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    error: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None]


class WebsiteProfile(UuidPk, Timestamps, Base):
    __tablename__ = "website_profiles"
    __table_args__ = (Index(None, "domain", "created_at"), Index(None, "job_id"))

    owner_id: Mapped[uuid.UUID] = fk("users.id")
    job_id: Mapped[uuid.UUID | None] = fk("scraping_jobs.id")
    domain: Mapped[str] = mapped_column(String(255))
    start_url: Mapped[str] = mapped_column(Text)
    profile: Mapped[Json] = mapped_column(JSONB)  # contracts.SiteProfile


class WorkerNode(Base):
    __tablename__ = "workers"

    id: Mapped[str] = mapped_column(String(160), primary_key=True)
    hostname: Mapped[str] = mapped_column(String(120))
    pid: Mapped[int]
    slots: Mapped[int]
    busy: Mapped[int] = mapped_column(default=0)
    cpu_percent: Mapped[float] = mapped_column(default=0.0)
    memory_percent: Mapped[float] = mapped_column(default=0.0)
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    heartbeat_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)


class AuditLog(UuidPk, Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index(None, "user_id", "created_at"),)

    user_id: Mapped[uuid.UUID | None] = fk("users.id", ondelete="SET NULL")
    action: Mapped[str] = mapped_column(
        String(60), index=True
    )  # job.created, bot.stopped, credential.deleted ...
    entity_type: Mapped[str] = mapped_column(String(40), default="")
    entity_id: Mapped[str] = mapped_column(String(64), default="")
    detail: Mapped[Json] = mapped_column(JSONB, default=dict)
    ip_address: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=utcnow, server_default=text("now()"))
