"""JSON shapes of the REST API and of live events. Workers publish the same shapes the API returns."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from omniscrape.contracts import ExtractionPlan, JobConfig, SchemaSpec, SiteProfile
from omniscrape.enums import BotType, ExportFormat, RecordStatus


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------- accounts


class UserOut(Out):
    id: uuid.UUID
    email: str
    display_name: str
    role: str
    created_at: datetime


class AuthStatus(BaseModel):
    setup_required: bool  # no accounts yet: show "create the first account"
    registration_open: bool
    user: UserOut | None = None


class RegisterIn(BaseModel):
    email: str = Field(max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: SecretStr = Field(min_length=10, max_length=200)
    display_name: str = Field("", max_length=120)


class LoginIn(BaseModel):
    email: str = Field(max_length=320)
    password: SecretStr = Field(max_length=200)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int


# ---------------------------------------------------------------- projects, schemas, credentials


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field("", max_length=2000)


class ProjectOut(Out):
    id: uuid.UUID
    name: str
    description: str
    created_at: datetime
    updated_at: datetime
    job_count: int = 0
    record_count: int = 0


class SchemaIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field("", max_length=2000)
    definition: SchemaSpec


class SchemaOut(Out):
    id: uuid.UUID
    name: str
    description: str
    definition: SchemaSpec
    created_at: datetime
    updated_at: datetime


class CredentialIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    domain: str = Field(min_length=1, max_length=255)
    scheme: Literal["bearer", "basic", "header", "query"]
    header_name: str = Field(
        "Authorization",
        max_length=120,
        pattern=r"^[A-Za-z0-9_\-]+$",
        description='For "query", the URL parameter that carries the key',
    )
    secret: SecretStr = Field(min_length=1, max_length=8192)  # basic: "username:password"
    authorized: Literal[True] = Field(description="The user confirms they are authorized to use this access")


class CredentialOut(Out):
    id: uuid.UUID
    name: str
    domain: str
    scheme: str
    header_name: str
    created_at: datetime
    last_used_at: datetime | None


# ---------------------------------------------------------------- jobs and bots


class InspectIn(BaseModel):
    url: str = Field(max_length=2048)
    instruction: str = Field("", max_length=4000)
    render: Literal["auto", "always", "never"] = "auto"
    identity: str = Field("", max_length=200)


class InspectOut(BaseModel):
    profile: SiteProfile
    plan: ExtractionPlan


class JobCreate(BaseModel):
    name: str | None = Field(None, max_length=200)
    project_id: uuid.UUID | None = None  # default project when omitted
    schema_id: uuid.UUID | None = None  # saved schema; config.extraction_schema wins when both are set
    instruction: str = Field("", max_length=4000)
    priority: int = Field(5, ge=0, le=9)
    config: JobConfig


class BotOut(Out):
    id: uuid.UUID
    job_id: uuid.UUID
    bot_type: str
    name: str
    assigned_domain: str
    status: str
    desired_state: str
    current_task: str
    pages_processed: int
    records_extracted: int
    errors_count: int
    bytes_downloaded: int
    active_seconds: float  # execution time so far
    cpu_percent: float
    memory_mb: float
    worker_id: str | None
    heartbeat_at: datetime | None
    restarts: int
    error: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    job_name: str | None = None  # filled by list endpoints
    progress: float | None = None  # 0..1: finished share of the work found so far, null when unknown


class BotPatch(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class JobOut(Out):
    id: uuid.UUID
    project_id: uuid.UUID
    schema_id: uuid.UUID | None
    name: str
    instruction: str
    status: str
    desired_state: str
    priority: int
    config: JobConfig
    plan: ExtractionPlan | None
    pages_crawled: int
    records_extracted: int
    failed_requests: int
    bytes_downloaded: int
    error_class: str | None
    error: str | None
    suggestion: str | None = None  # errors.advice_for(error_class) when error_class is set
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime
    queue: dict[str, int] = Field(default_factory=dict)  # crawl_targets by status
    record_counts: dict[str, int] = Field(default_factory=dict)  # records by status; same


class LogOut(Out):
    id: uuid.UUID
    seq: int
    job_id: uuid.UUID
    bot_id: uuid.UUID | None
    level: str
    event: str
    message: str
    context: dict[str, Any]
    created_at: datetime


class MetricOut(Out):
    bot_id: uuid.UUID
    pages: int
    records: int
    errors: int
    bytes_downloaded: int
    cpu_percent: float
    memory_mb: float
    sampled_at: datetime


class SiteOut(BaseModel):
    """How one of a job's sites went."""

    domain: str
    url: str  # the address that was given for it
    read: int = 0
    records: int = 0
    waiting: int = 0
    closed: int = 0
    failed: int = 0
    skipped: int = 0
    error_class: str | None = None
    error: str | None = None  # the most common reason for what couldn't be read


class PageOut(Out):
    id: uuid.UUID
    bot_id: uuid.UUID | None
    url: str
    final_url: str
    canonical_url: str | None
    depth: int
    status_code: int | None
    content_type: str
    content_length: int
    change_status: str
    method: str
    title: str | None
    description: str | None
    internal_links: int
    external_links: int
    page_metadata: dict[str, Any]
    elapsed_ms: int
    duplicate_of: uuid.UUID | None
    fetched_at: datetime


class TargetOut(Out):
    id: uuid.UUID
    kind: str
    url: str
    depth: int
    priority: int
    status: str
    attempts: int
    error_class: str | None
    error: str | None
    suggestion: str | None = None
    updated_at: datetime


# ---------------------------------------------------------------- records and exports


class RecordOut(Out):
    id: uuid.UUID
    job_id: uuid.UUID
    bot_id: uuid.UUID | None
    page_id: uuid.UUID | None
    record_type: str
    source_url: str
    data: dict[str, Any]
    method: str
    confidence: float
    status: str
    duplicate_of: uuid.UUID | None
    issues: list[dict[str, Any]]
    created_at: datetime


class RecordDetail(RecordOut):
    raw_data: dict[str, Any] | None
    page: PageOut | None = None
    duplicates: list[RecordOut] = Field(default_factory=list)


class ColumnInfo(BaseModel):
    key: str  # key inside record.data
    label: str
    type: str  # text, number, date, url, boolean, list, object
    coverage: float  # share of matching records with a value


class RecordPage(BaseModel):
    items: list[RecordOut]
    total: int
    columns: list[ColumnInfo]


class RecordFacets(BaseModel):
    record_types: dict[str, int]
    statuses: dict[str, int]
    methods: dict[str, int]
    bots: list[dict[str, Any]]  # {id, name, bot_type, count}


class FieldFilter(BaseModel):
    field: str = Field(max_length=120)
    op: Literal["contains", "equals", "not_equals", "gt", "lt", "empty", "not_empty"]
    value: str = Field("", max_length=500)


class ExportOptions(BaseModel):
    record_ids: list[uuid.UUID] = Field(
        default_factory=list, max_length=50_000
    )  # empty means every matching record
    record_types: list[str] = Field(default_factory=list)
    bot_ids: list[uuid.UUID] = Field(default_factory=list)
    statuses: list[RecordStatus] = Field(default_factory=lambda: [RecordStatus.VALID])
    fields: list[str] = Field(default_factory=list)  # empty means all
    search: str = Field("", max_length=300)
    filters: list[FieldFilter] = Field(default_factory=list, max_length=20)
    include_metadata: bool = (
        True  # _record_id, _record_type, _source_url, _crawled_at, _bot, _method, _confidence, _job_id
    )


class ExportIn(BaseModel):
    job_id: uuid.UUID
    format: ExportFormat
    options: ExportOptions = Field(default_factory=ExportOptions)


class ExportOut(Out):
    id: uuid.UUID
    job_id: uuid.UUID
    format: str
    options: dict[str, Any]
    status: str
    record_count: int
    file_name: str | None
    file_size: int | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    job_name: str | None = None


# ---------------------------------------------------------------- system


class WorkerOut(Out):
    id: str
    hostname: str
    pid: int
    slots: int
    busy: int
    cpu_percent: float
    memory_percent: float
    started_at: datetime
    heartbeat_at: datetime
    healthy: bool = True


class BotTypeInfo(BaseModel):
    type: BotType
    label: str
    description: str
    consumes: list[str]
    uses_network: bool


class AuditOut(Out):
    id: uuid.UUID
    user_id: uuid.UUID | None
    action: str
    entity_type: str
    entity_id: str
    detail: dict[str, Any]
    ip_address: str | None
    created_at: datetime


class Page[T](BaseModel):
    items: list[T]
    total: int
