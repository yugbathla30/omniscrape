"""Shared vocabulary. Stored as plain strings, so new values never need a migration."""

from enum import StrEnum


class UserRole(StrEnum):
    ADMIN = "admin"
    MEMBER = "member"


class BotType(StrEnum):
    DISCOVERY = "discovery"
    BROWSER = "browser"
    API = "api"
    DOCUMENT = "document"
    STRUCTURED_DATA = "structured_data"
    MEDIA = "media"
    VALIDATION = "validation"


class BotStatus(StrEnum):
    QUEUED = "queued"  # waiting for a free worker slot
    STARTING = "starting"  # a worker claimed it and is launching the bot process
    RUNNING = "running"
    IDLE = "idle"  # alive, no matching work right now, slot released
    PAUSED = "paused"  # work saved, slot released, resumes where it left off
    STOPPING = "stopping"
    STOPPED = "stopped"  # ended by a person
    COMPLETED = "completed"
    FAILED = "failed"


class JobStatus(StrEnum):
    QUEUED = "queued"
    PREPARING = "preparing"  # inspecting the site and planning
    RUNNING = "running"
    PAUSED = "paused"
    STOPPING = "stopping"
    STOPPED = "stopped"
    COMPLETED = "completed"
    FAILED = "failed"


ACTIVE_JOB_STATUSES = (
    JobStatus.QUEUED,
    JobStatus.PREPARING,
    JobStatus.RUNNING,
    JobStatus.PAUSED,
    JobStatus.STOPPING,
)
FINAL_JOB_STATUSES = (JobStatus.STOPPED, JobStatus.COMPLETED, JobStatus.FAILED)
LIVE_BOT_STATUSES = (
    BotStatus.STARTING,
    BotStatus.RUNNING,
    BotStatus.STOPPING,
)  # a process exists for the bot
FINAL_BOT_STATUSES = (BotStatus.STOPPED, BotStatus.COMPLETED, BotStatus.FAILED)


class DesiredState(StrEnum):
    """What a person asked for. The bot converges on it."""

    RUN = "run"
    PAUSE = "pause"
    STOP = "stop"


class TargetKind(StrEnum):
    """Kinds of work on a job's frontier. Each bot type declares which kinds it consumes."""

    PAGE = "page"  # fetch over HTTP and discover links
    RENDER = "render"  # open in a browser
    API = "api"  # JSON, XML or feed endpoint
    DOCUMENT = "document"  # PDF, DOCX, XLSX, PPTX, CSV, TXT, MD
    STRUCTURED = "structured"  # stored page: embedded structured data
    MEDIA = "media"  # stored page: image, video and audio metadata


class TargetStatus(StrEnum):
    PENDING = "pending"
    LEASED = "leased"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"  # out of scope, robots.txt, over the limit, unchanged
    BLOCKED = "blocked"  # CAPTCHA, login or paywall. Never bypassed.


class RecordStatus(StrEnum):
    RAW = "raw"
    VALID = "valid"
    INVALID = "invalid"
    DUPLICATE = "duplicate"


class FieldType(StrEnum):
    TEXT = "text"
    NUMBER = "number"
    CURRENCY = "currency"
    DATE = "date"
    URL = "url"
    EMAIL = "email"
    PHONE = "phone"
    BOOLEAN = "boolean"
    LIST = "list"
    IMAGE = "image"


class RenderMode(StrEnum):
    AUTO = "auto"
    ALWAYS = "always"
    NEVER = "never"


class ExportFormat(StrEnum):
    CSV = "csv"
    JSON = "json"
    JSONL = "jsonl"
    XLSX = "xlsx"
    SQLITE = "sqlite"
    POSTGRES = "postgres"  # .sql file that psql loads
    POSTGRES_TABLE = "postgres_table"  # writes into the database set in OMNI_EXPORT_POSTGRES_URL


class ExportStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ErrorClass(StrEnum):
    """Why something did not work. Drives retries and the suggestions shown to people."""

    TIMEOUT = "timeout"
    CONNECTION = "connection"
    DNS = "dns"
    TLS = "tls"
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"
    NOT_FOUND = "not_found"
    CLIENT_ERROR = "client_error"
    ROBOTS_DISALLOWED = "robots_disallowed"
    SSRF_BLOCKED = "ssrf_blocked"
    OUT_OF_SCOPE = "out_of_scope"
    AUTH_REQUIRED = "auth_required"
    CAPTCHA = "captcha"
    REFUSED = "refused"  # 403 and 451: the site answers, and the answer is no
    PAYWALL = "paywall"
    TOO_LARGE = "too_large"
    TOO_MANY_REDIRECTS = "too_many_redirects"
    UNSUPPORTED_CONTENT = "unsupported_content"
    NEEDS_JAVASCRIPT = "needs_javascript"
    PARSE_ERROR = "parse_error"
    NO_DATA = "no_data"
    LLM_ERROR = "llm_error"
    BROWSER_ERROR = "browser_error"
    INTERNAL = "internal"


TRANSIENT_ERRORS = frozenset(
    {
        ErrorClass.TIMEOUT,
        ErrorClass.CONNECTION,
        ErrorClass.DNS,
        ErrorClass.RATE_LIMITED,
        ErrorClass.SERVER_ERROR,
        ErrorClass.BROWSER_ERROR,
    }
)
ACCESS_RESTRICTED_ERRORS = frozenset(
    {ErrorClass.CAPTCHA, ErrorClass.REFUSED, ErrorClass.AUTH_REQUIRED, ErrorClass.PAYWALL}
)
