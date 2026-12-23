# Module contracts

Every subsystem codes against `omniscrape.contracts`, `omniscrape.enums`, `omniscrape.errors`, `omniscrape.schemas` and the
interfaces below. A change to one of these four files reaches every package, so prefer adding to them over changing what is there.

## How a job runs

1. `POST /jobs` stores a `scraping_jobs` row and enqueues `prepare_job`.
2. `prepare_job` inspects the site (`detection`), plans (`planner`), creates one `bots` row and one `bot_assignments` row per
   bot type, seeds `crawl_targets`, and enqueues `run_bot` for each bot.
3. `run_bot` (a Dramatiq actor) supervises **one child process per bot**. The process leases `crawl_targets` rows of the kinds
   its bot type consumes, works on them, writes pages, records and logs, and adds new targets.
   - Discovery consumes `page`. It runs a Scrapy spider whose requests go through `SafeFetcher`. It stores the page, saves
     links as new targets, runs the content extractors, and adds `structured` and `media` targets for the stored page. Pages
     that need JavaScript become `render` targets instead.
   - Browser consumes `render`. Same as above with Playwright, plus scrolling, and JSON calls the page makes become `api` targets.
   - API consumes `api`, Document consumes `document`. Both fetch through `SafeFetcher`.
   - Structured data and Media consume `structured` and `media`. They read stored pages and don't refetch them.
   - Validation consumes `extracted_records` with status `raw`.
4. A bot with no work left exits and becomes `idle`, which frees its slot. The scheduler wakes it when work appears, requeues
   expired leases, restarts crashed bots, and finishes the job when nothing is left.

## net

```python
# net/urls.py
normalize_url(url: str, base: str | None = None) -> str | None   # absolute http(s) URL in canonical form, None if unusable
url_hash(normalized: str) -> str                                 # 32 hex chars
registrable_domain(url_or_host: str) -> str                      # "shop.example.co.uk" -> "example.co.uk"; IPs and localhost return host itself
host_of(url: str) -> str                                         # lower case, no port
class UrlScope:                                                   # built once per job
    def __init__(self, start_urls, allowed_domains, include_patterns, exclude_patterns)
    def in_domain(self, url) -> bool                              # host equals or is a subdomain of an allowed domain. Empty list means the start URLs' own hosts (www. ignored)
    def allows(self, url) -> bool                                 # in_domain, matches an include pattern (if any), matches no exclude pattern. Start URLs always pass include patterns
content_hash(data: bytes) -> str                                 # 32 hex chars
simhash64(text: str) -> int                                      # signed 64-bit, fits BIGINT
hamming(a: int, b: int) -> int
extract_links_fast(html: str, base_url: str) -> list[str]        # normalized, unique, document order (href of a/area, plus link rel=next)
NATIVE: bool                                                      # True when the Rust module is loaded

# net/ssrf.py
class SsrfGuard:
    def __init__(self, allow_hosts: Iterable[str] = (), allowed_ports: Iterable[int] = ..., resolver=None)
    def check_url(self, url: str) -> None                         # scheme, credentials in URL, port, literal IPs, blocked names. Raises SsrfError
    async def resolve(self, host: str, port: int) -> list[str]    # every resolved address must be public, else SsrfError. FetchError(DNS) when it does not resolve

# net/fetcher.py
class SafeFetcher:
    def __init__(self, settings: Settings, *, redis=None, guard=None, scope: Callable[[str], bool] | None = None,
                 auth: AuthSpec | None = None, crawl_delay: float | None = None, max_concurrency: int | None = None,
                 timeout: float | None = None, on_retry: RetryCallback | None = None)
    async def fetch(self, url: str, *, accept: str | None = None, headers: dict[str, str] | None = None,
                    etag: str | None = None, last_modified: str | None = None, max_bytes: int | None = None,
                    first_bytes: int | None = None, respect_robots: bool = True, check_scope: bool = True,
                    retries: int | None = None) -> FetchResult    # raises FetchError with an ErrorClass
    async def robots_for(self, url: str) -> RobotsRules
    async def aclose(self) -> None                                # also an async context manager

# net/robots.py
@dataclass class RobotsRules: found: bool; status_code: int | None; crawl_delay: float | None; sitemaps: list[str]
    def allowed(self, url: str) -> bool

# net/ratelimit.py
class DomainLimiter:                                              # Redis when given, else in-process
    def __init__(self, redis=None, *, min_delay: float, max_concurrency: int)
    @asynccontextmanager async def slot(self, domain: str, *, delay: float, concurrency: int) -> AsyncIterator[None]
    async def cooldown(self, domain: str, seconds: float) -> None # after 429 / Retry-After

# net/guard_proxy.py: loopback forward proxy that Chromium is launched behind
class GuardProxy:
    def __init__(self, guard: SsrfGuard)
    async def start(self) -> str                                  # "http://127.0.0.1:<port>"
    async def stop(self) -> None
    bytes_received: int; blocked: list[str]
```

`fetch` order: normalize, `check_url`, scope, robots, limiter slot, connect to a verified address, follow redirects itself
(every hop repeats all checks; credentials are dropped when the host leaves the credential's domain), size limit, classify,
retry transient errors with exponential backoff and jitter, honour `Retry-After`. A 304 returns `not_modified=True`. 4xx/5xx raise.

## extraction

```python
# extraction/pipeline.py. Pure CPU, no network, no database. Called in a thread.
@dataclass class PageAnalysis: title, description, canonical_url, language, hierarchy (list[{level,text}]), links: list[LinkInfo],
    internal_links: int, external_links: int, text: str, metadata: dict, next_page_urls: list[str], restriction: ErrorClass | None,
    needs_javascript: bool, infinite_scroll: bool
def analyze_page(doc: PageDocument, *, scope_domain: Callable[[str], bool]) -> PageAnalysis
def extract_content(doc: PageDocument, schema: SchemaSpec | None, data_types: Collection[str]) -> list[RecordDraft]
    # data types handled here: custom (schema), articles, tables, comments
def extract_structured(doc: PageDocument, schema: SchemaSpec | None) -> list[RecordDraft]     # JSON-LD, microdata, RDFa, OpenGraph, embedded JSON
def extract_media(doc: PageDocument) -> list[RecordDraft]                                      # image, video, audio + caption track URLs
def parse_media_probe(url, content_type, head: bytes, total_size) -> dict[str, Any]            # dimensions, format, EXIF, ID3
def parse_captions(text: str) -> dict[str, Any]                                                # VTT/SRT -> {transcript, cue_count, duration_seconds}

# extraction/documents.py
def extract_document(url: str, content_type: str, body: bytes, schema: SchemaSpec | None) -> list[RecordDraft]   # "document" record + "table_row" records
SUPPORTED_DOCUMENTS: dict[str, tuple[str, ...]]                  # kind -> extensions; is_document_url(url), document_kind(url, content_type)

# extraction/apis.py
def parse_api(url, content_type, body: bytes, schema) -> ApiPayload      # .records: list[RecordDraft], .next_urls: list[str], .kind "json"|"xml"|"feed"|"openapi", .total
def find_api_endpoints(doc: PageDocument) -> list[str]                    # same-site endpoints the page itself advertises or calls

# extraction/validate.py
def normalize_record(data: dict, schema: SchemaSpec | None) -> tuple[dict, list[issue]]        # issue = {field, code, message}
def fingerprint(record_type: str, data: dict) -> str                                            # 32 hex
def dedupe_keys(record_type, data, schema, source_url, is_detail) -> list[str]                  # any shared key + no conflict = same thing
def conflicts(a: dict, b: dict, schema) -> bool
def merge(primary: dict, other: dict) -> dict                                                   # fill gaps, never overwrite

# detection/engine.py
def classify(result: FetchResult | None, analysis: PageAnalysis | None, doc: PageDocument | None, *, robots, sitemaps, error: FetchError | None = None) -> SiteProfile
async def inspect_site(url: str, fetcher: SafeFetcher) -> tuple[SiteProfile, PageDocument | None]
async def discover_sitemaps(url: str, fetcher: SafeFetcher, rules: RobotsRules, limit: int) -> tuple[list[str], list[SitemapEntry]]  # sitemap urls, entries
```

Record types used across the app: the schema's `entity` for custom records, `article`, `table_row`, `comment`, `review`,
`structured`, `api_item`, `feed_item`, `document`, `image`, `video`, `audio`.

## llm and planner

```python
# llm/base.py
class LLMProvider(ABC): name: str; model: str; async def complete_json(self, *, system: str, prompt: str, schema: dict) -> dict; async def aclose()
register_provider(name)(cls); get_provider(settings) -> LLMProvider | None         # None when disabled
# planner/planner.py
async def make_plan(instruction: str, config: JobConfig, profile: SiteProfile | None, sample: PageDocument | None, llm: LLMProvider | None) -> ExtractionPlan
    # never raises for a model failure: falls back to rules and adds a warning
# llm/extract.py
class LLMExtractor:   # one per bot process; caches selectors per page template; enforces the per-job call budget
    def __init__(self, provider, settings, *, take_call: Callable[[], Awaitable[bool]])
    async def extract(self, doc: PageDocument, schema: SchemaSpec) -> list[RecordDraft]   # [] when nothing found
```

## orchestration

```python
# orchestration/service.py (used by the API; the caller commits, then calls the returned/enqueue functions)
async def create_job(session, user, payload: JobCreate) -> ScrapingJob
async def set_job_state(session, job, action: Literal["pause","resume","stop"]) -> None      # raises ValueError with a readable message when not possible
async def set_bot_state(session, bot, action) -> None
async def job_out(session, job) -> JobOut;  async def bots_out(session, bots) -> list[BotOut] # fills queue, record_counts, progress, job_name
async def queue_length(session, owner_id | None) -> int
def enqueue_prepare(job_id); def enqueue_export(export_id)                                    # sync, call after commit
# orchestration/events.py
channel_for(user_id) -> str                                                                    # Redis pub/sub channel carrying JSON events
async def publish(redis, user_id, type, job_id, data: BaseModel | dict) -> None
# storage.py: BlobStore: async put(data: bytes, suffix) -> key; async get(key) -> bytes; path_for(key) -> Path; async delete(key)
# net redis client: orchestration/redis.py get_redis() -> redis.asyncio.Redis
```

`export/runner.py` provides `async def run_export(export_id: uuid.UUID) -> None`; the `run_export_job` actor calls it.

## Test site

`tests/testsite` is a Starlette app. In `backend/tests`: `python -m testsite --port 9000`. Tests import
`testsite.server.running_site()` (context manager yielding the base URL, uvicorn in a thread).

| Path | What it is |
|---|---|
| `/` | home, links to every section, OpenGraph, JSON-LD Organization |
| `/robots.txt` | disallows `/private/`, lists `/sitemap.xml`, no crawl delay |
| `/sitemap.xml` | sitemap index with two children, one gzipped |
| `/jobs?page=1..3` | static list, 25 openings over 3 pages, rel=next. Cards have title, company, location, posted date, salary on some, link to detail |
| `/jobs/{id}` | detail page with JSON-LD JobPosting, requirements ("3+ years"), application URL |
| `/products` , `/products/{id}` | product cards + detail with microdata and reviews |
| `/blog`, `/blog/{slug}` | articles with byline, date, comments; one near-duplicate pair; canonical pointing elsewhere on one |
| `/tables` | table with headers, one with rowspan/colspan |
| `/spa` | empty root + script that fetches `/api/v1/listings?page=N` and renders it |
| `/infinite` | loads `/api/v1/feed?cursor=` on scroll, 60 items in total |
| `/api/v1/listings`, `/api/v1/feed`, `/api/v1/catalog.xml`, `/feed.xml`, `/openapi.json` | page-number, cursor, XML, RSS, OpenAPI |
| `/api/secure/orders` | 401 without `Authorization: Bearer demo-token` |
| `/docs/` | links to generated report.pdf (text, a table, metadata), data.csv, workbook.xlsx, brief.docx, slides.pptx, notes.txt, readme.md |
| `/gallery` | images with alt text and figcaption, video with a VTT caption track, audio |
| `/private/secret` | disallowed by robots.txt. Counts hits at `/_stats` so tests can prove it was never fetched |
| `/flaky?key=k&fail=2` | 503 the first n times per key, then 200 |
| `/slow?ms=`, `/status/{code}`, `/ratelimited` | timing and errors; `/ratelimited` returns 429 with Retry-After: 1 every other request |
| `/redirect?to=` | 302 to anything, including private addresses, for SSRF tests |
| `/captcha`, `/login-wall`, `/paywall` | restricted pages |
| `/_stats`, `/_reset` | hits per path with timestamps, and the highest number of concurrent requests |
