"""Types that cross module boundaries. Every subsystem codes against these, not against each other."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omniscrape.enums import BotType, ExportFormat, FieldType, RenderMode

if TYPE_CHECKING:
    from lxml.html import HtmlElement
    from selectolax.lexbor import LexborHTMLParser

# --------------------------------------------------------------------------- user-facing configuration

FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")

_CONTACT = re.compile(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}|https?://[^\s]+\.[^\s]+")
_PRETENDS = re.compile(
    r"mozilla|applewebkit|chrome|safari|firefox|gecko|edg(?:e|a|ios)?/|opera|trident|msie|googlebot|bingbot|slurp|duckduckbot|baiduspider|yandex|gptbot|facebookexternalhit",
    re.I,
)


def check_identity(value: str) -> str:
    """An honest User-Agent: it names a contact and doesn't pose as a browser or as somebody else's crawler."""
    value = " ".join(value.split())
    if not value:
        return ""
    if not value.isascii() or not value.isprintable():
        raise ValueError("Use plain letters, numbers and punctuation in the identity")
    if _PRETENDS.search(value):
        raise ValueError(
            "The identity can't pose as a browser or another company's crawler. Write your own name and email address"
        )
    if not _CONTACT.search(value):
        raise ValueError("Add an email address or web page, for example: Acme Research data@acme.com")
    return value


DataType = Literal["custom", "articles", "tables", "structured", "comments", "media", "documents", "api"]
ALL_DATA_TYPES: tuple[DataType, ...] = (
    "custom",
    "articles",
    "tables",
    "structured",
    "comments",
    "media",
    "documents",
    "api",
)


class FieldSpec(BaseModel):
    """One field a person wants from each record."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="snake_case key in the output")
    type: FieldType = FieldType.TEXT
    description: str = Field("", max_length=500)
    required: bool = False
    identity: bool = Field(False, description="Part of what makes two records the same thing")
    selector: str | None = Field(
        None, max_length=500, description="CSS selector, or XPath when it starts with / or ./"
    )
    attribute: str | None = Field(
        None, max_length=60, description="Read this attribute instead of the text, e.g. href"
    )

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
        if not FIELD_NAME.match(value):
            raise ValueError("Use letters, numbers and underscores, starting with a letter")
        return value


class SchemaSpec(BaseModel):
    """What one record looks like, e.g. entity "job_opening" with title, company, salary."""

    model_config = ConfigDict(extra="forbid")

    entity: str = Field(
        "item", max_length=63, description="snake_case singular name; becomes the record type"
    )
    description: str = Field("", max_length=1000)
    item_selector: str | None = Field(
        None, max_length=500, description="CSS selector (or XPath) matching one record on a page"
    )
    fields: list[FieldSpec] = Field(min_length=1, max_length=60)

    @field_validator("entity")
    @classmethod
    def _entity(cls, value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_") or "item"

    @model_validator(mode="after")
    def _unique(self) -> SchemaSpec:
        names = [f.name for f in self.fields]
        if len(names) != len(set(names)):
            raise ValueError("Field names must be unique")
        return self


class JobConfig(BaseModel):
    """Everything a person can configure about a crawl. Server ceilings are applied on top."""

    model_config = ConfigDict(extra="forbid")

    start_urls: list[str] = Field(min_length=1, max_length=50)
    max_depth: int = Field(3, ge=0, le=50)
    max_pages: int = Field(100, ge=1, le=1_000_000)
    allowed_domains: list[str] = Field(
        default_factory=list, max_length=100, description="Empty means the start URLs' own hosts"
    )
    include_patterns: list[str] = Field(
        default_factory=list,
        max_length=50,
        description="Globs (* wildcard) or re:<regex>, matched against the URL",
    )
    exclude_patterns: list[str] = Field(default_factory=list, max_length=50)
    crawl_delay_seconds: float = Field(0.5, ge=0, le=120)
    max_concurrency: int = Field(4, ge=1, le=32)
    page_timeout_seconds: float = Field(30, ge=1, le=300)
    render: RenderMode = RenderMode.AUTO
    follow_links: bool = True
    use_sitemap: bool = True
    incremental: bool = Field(
        False, description="Skip pages that have not changed since this project's last crawl"
    )
    probe_media: bool = Field(
        False, description="Read the first bytes of media files for size, dimensions and tags"
    )
    max_scrolls: int = Field(10, ge=0, le=200)
    bot_types: list[BotType] = Field(default_factory=list, description="Empty means chosen automatically")
    data_types: list[DataType] = Field(default_factory=list, description="Empty means chosen automatically")
    extraction_schema: SchemaSpec | None = None
    credential_id: str | None = None
    identity: str = Field(
        "",
        max_length=200,
        description="Who is asking, as a name and an email address or web page. Sent as the User-Agent; some sites, such as SEC EDGAR, require it",
    )
    output_format: ExportFormat = ExportFormat.JSON
    export_on_finish: bool = False

    @field_validator("start_urls")
    @classmethod
    def _urls(cls, value: list[str]) -> list[str]:
        cleaned = []
        for url in value:
            url = url.strip()
            if "://" not in url:
                url = f"https://{url}"
            if not re.match(r"^https?://[^/\s]+", url, re.I):
                raise ValueError(f"Not a web address: {url}")
            if len(url) > 2048:
                raise ValueError("Address is too long")
            cleaned.append(url)
        return list(dict.fromkeys(cleaned))

    @field_validator("identity")
    @classmethod
    def _identity(cls, value: str) -> str:
        return check_identity(value)

    @field_validator("include_patterns", "exclude_patterns")
    @classmethod
    def _patterns(cls, value: list[str]) -> list[str]:
        for pattern in value:
            if len(pattern) > 300:
                raise ValueError("Pattern is too long")
            if pattern.startswith("re:"):
                try:
                    re.compile(pattern[3:])
                except re.error as exc:
                    raise ValueError(f"Invalid regular expression {pattern!r}: {exc}") from exc
        return [p for p in value if p.strip()]


# --------------------------------------------------------------------------- planning and detection


class ExtractionPlan(BaseModel):
    """What the planner decided for a job, in a form people can read and edit."""

    summary: str = ""
    planner: str = Field(
        "rules", description='"rules" or the model that wrote the plan, e.g. "ollama:llama3.1"'
    )
    extraction_schema: SchemaSpec | None = None
    bot_types: list[BotType] = Field(default_factory=list)
    data_types: list[DataType] = Field(default_factory=list)
    url_hints: list[str] = Field(
        default_factory=list, description="Words that make a URL or link text more likely to be relevant"
    )
    max_pages: int | None = Field(None, description='Named in the instructions, as in "up to 500 pages"')
    max_depth: int | None = None
    output_format: ExportFormat | None = Field(
        None, description='Named in the instructions, as in "export as CSV"'
    )
    steps: list[str] = Field(default_factory=list, description="Short sentences shown to people")
    warnings: list[str] = Field(default_factory=list)


class Signal(BaseModel):
    """One classification with its evidence."""

    detected: bool
    confidence: float = Field(ge=0, le=1)
    evidence: list[str] = Field(default_factory=list)


SiteTrait = Literal[
    "static_html",
    "javascript_heavy",
    "single_page_app",
    "structured_data",
    "api_backed",
    "paginated",
    "infinite_scroll",
    "documents",
]


class SiteProfile(BaseModel):
    """Result of the compatibility engine for one site."""

    url: str
    final_url: str
    domain: str
    status_code: int | None = None
    title: str | None = None
    description: str | None = None
    traits: dict[SiteTrait, Signal] = Field(default_factory=dict)
    technologies: list[str] = Field(default_factory=list)
    strategy: list[str] = Field(
        default_factory=list, description="Extraction methods in the order they will be tried"
    )
    recommended_bots: list[BotType] = Field(default_factory=list)
    render_required: bool = False
    api_endpoints: list[str] = Field(default_factory=list)
    document_links: list[str] = Field(default_factory=list)
    sitemap_urls: list[str] = Field(default_factory=list)
    robots: dict[str, Any] = Field(
        default_factory=dict, description="{found, crawl_delay, start_url_allowed, sitemaps}"
    )
    warnings: list[str] = Field(default_factory=list)
    failure: dict[str, str] | None = Field(
        None, description="{error_class, reason, suggestion} when the site could not be read"
    )


# --------------------------------------------------------------------------- runtime values


@dataclass(slots=True)
class AuthSpec:
    """A decrypted credential. Only ever sent to `domain` and its subdomains, never across a redirect elsewhere."""

    domain: str
    scheme: Literal["bearer", "basic", "header", "query"]
    secret: str
    header_name: str = "Authorization"  # for "query", the name of the URL parameter

    def __repr__(self) -> str:  # keep secrets out of logs and tracebacks
        return f"AuthSpec(domain={self.domain!r}, scheme={self.scheme!r}, secret=***)"


@dataclass(slots=True)
class FetchResult:
    url: str
    final_url: str
    status_code: int
    headers: dict[str, str]  # keys in lower case
    body: bytes
    content_type: str = ""  # media type only, lower case
    charset: str | None = None
    elapsed_ms: int = 0
    redirects: list[str] = field(default_factory=list)
    attempts: int = 1
    not_modified: bool = False
    truncated: bool = False  # only when a byte range was requested

    @property
    def text(self) -> str:
        for encoding in (self.charset, "utf-8"):
            if encoding:
                try:
                    return self.body.decode(encoding)
                except (LookupError, UnicodeDecodeError):
                    continue
        return self.body.decode("utf-8", errors="replace")


@dataclass
class PageDocument:
    """A page of HTML with its parse trees, shared by every extractor so nothing is parsed twice."""

    url: str  # final URL, the base for relative links (unless <base> says otherwise)
    html: str
    status_code: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    rendered: bool = False
    depth: int = 0

    @cached_property
    def fast(self) -> LexborHTMLParser:
        """Selectolax tree. Read-only by convention: clone before changing anything."""
        from selectolax.lexbor import LexborHTMLParser

        return LexborHTMLParser(self.html)

    @cached_property
    def tree(self) -> HtmlElement:
        """lxml tree, for XPath and structural work. Read-only by convention."""
        from lxml import html as lxml_html

        parser = lxml_html.HTMLParser(encoding="utf-8", remove_comments=True, huge_tree=False)
        source = self.html.encode("utf-8", errors="replace")
        return lxml_html.document_fromstring(source or b"<html></html>", parser=parser, base_url=self.url)


@dataclass(slots=True)
class RecordDraft:
    """A record an extractor found, before it is saved and validated."""

    record_type: str
    data: dict[str, Any]
    method: str  # e.g. "selectors", "json_ld", "table", "repeated_blocks", "llm", "pdf"
    confidence: float = 0.5
    source_url: str = ""
    is_detail: bool = False  # True when the page is about this one record


@dataclass(slots=True)
class LinkInfo:
    url: str  # absolute, not normalized
    text: str = ""
    rel: str = ""
    kind: Literal["page", "document", "media", "api", "pagination"] = "page"


RetryCallback = Callable[[str, int, float, Exception], None]  # url, attempt, wait_seconds, error
