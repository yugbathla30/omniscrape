# OMNISCRAPE

Self-hosted web scraping with a dashboard: give it addresses and a sentence, get back a validated table.

![A crawl of twelve CSV files while it runs: totals, bots and the log](docs/images/crawl-running.png)

## Contents

1. [Overview](#1-overview)
2. [System architecture](#2-system-architecture)
3. [Core logic and algorithms](#3-core-logic-and-algorithms)
4. [Repository structure](#4-repository-structure)
5. [Tech stack and key dependencies](#5-tech-stack-and-key-dependencies)
6. [Data models, API and CLI](#6-data-models-api-and-cli)
7. [Engineering decisions and trade-offs](#7-engineering-decisions-and-trade-offs)
8. [Setup, configuration and usage](#8-setup-configuration-and-usage)
9. [Testing and verification](#9-testing-and-verification)
10. [Known limitations and future work](#10-known-limitations-and-future-work)

## 1. Overview

OMNISCRAPE is a self-hosted scraper with a web dashboard. You give it one or more addresses and a sentence such as "Get symbol, sector and
headquarters for every company. Export as CSV." It inspects the site, turns the sentence into a typed schema, runs the bots that fit, and
stores validated, deduplicated records that you can browse and export.

It solves three problems that a single script usually leaves open:

- **Different kinds of source in one run.** Static HTML, pages that need JavaScript, JSON and XML APIs, feeds, PDF, Office files and CSV end
  up as the same kind of record.
- **Long crawls that survive failures.** The work queue is in PostgreSQL. A crashed bot, worker or scheduler loses no page and saves none twice.
- **Knowing why something is missing.** Every address ends in a state with a reason: read, skipped, closed to bots, or failed.

It does not solve CAPTCHAs, get past sign-ins or paywalls, pose as a person's browser, or ignore robots.txt. Such pages are reported as closed.

**Quick start** (needs Docker with Compose 2.24 or newer):

```sh
git clone https://github.com/yugbathla30/omniscrape.git && cd omniscrape
make up       # writes .env with random secrets, builds the images, starts everything
```

Then open http://localhost:8080. The first account you create becomes the administrator. [Section 8](#8-setup-configuration-and-usage) has the details.

## 2. System architecture

```mermaid
flowchart LR
    user(["Browser or API client"]) -->|"HTTP, WebSocket"| nginx["frontend<br/>nginx + React build"]
    nginx -->|"/api, /health"| api["api<br/>FastAPI"]
    api --> pg[("PostgreSQL<br/>jobs, queue, records, logs")]
    api <-->|"messages, events, sign-in limits"| redis[("Redis")]
    scheduler["scheduler<br/>one leader"] --> pg
    scheduler <-->|"leader lock, messages"| redis
    subgraph worker ["worker (one or more containers)"]
        supervisor["supervisor<br/>8 slots by default"] --> bot["bot process"]
        supervisor --> chromium["browser bot process<br/>+ Chromium"]
        supervisor --> task["planning or export process"]
    end
    redis -->|"Dramatiq queues"| supervisor
    bot & chromium & task --> pg
    bot & chromium & task <--> files[/"storage volume<br/>pages, exports"/]
    api --> files
    bot & task -->|"SafeFetcher"| web(("Websites"))
    chromium -->|"GuardProxy"| web
```

| Component | Command | Responsibility | Boundary |
|---|---|---|---|
| `frontend` | nginx | Serves the dashboard, proxies `/api` | The only published port, on 127.0.0.1 |
| `api` | `omniscrape api` | REST and WebSocket API, accounts, inspecting a site before a job exists | Never runs a crawl |
| `scheduler` | `omniscrape scheduler` | Wakes bots that have work, recovers from crashes, finishes jobs | Decides from the database only. Fetches nothing |
| `worker` | `omniscrape worker` | Runs bots, planning and exports, each in its own child process | The only place where page content is parsed in a crawl |
| `migrate` | `omniscrape migrate` | Applies Alembic migrations, then exits | Runs before the others start |
| PostgreSQL | | Source of truth: jobs, bots, frontier, pages, records, logs | Internal network without a route out |
| Redis | | Dramatiq messages, live events, rate limits, robots.txt cache | Losing it loses no results |

From a request to a record:

```mermaid
sequenceDiagram
    participant C as Client
    participant A as api
    participant P as PostgreSQL
    participant R as Redis
    participant W as worker
    participant S as scheduler
    C->>A: POST /api/v1/jobs {instruction, config}
    A->>P: insert scraping_jobs (queued)
    A->>R: prepare_job message
    R->>W: prepare_job
    W->>W: inspect each site, make a plan
    W->>P: insert bots, seed crawl_targets, status running
    W->>R: one run_bot message per bot
    loop until no target is open
        W->>P: lease targets (SKIP LOCKED)
        W->>W: fetch, extract
        W->>P: page + records + new targets + settled lease, one transaction
        W->>R: progress events
        R-->>A: events
        A-->>C: WebSocket
        S->>P: idle bot with new work? queue it again
    end
    W->>P: Validation bot: raw records become valid, invalid or duplicate
    S->>P: nothing left: job completed
    S->>R: export message, if one was asked for
```

Interfaces between the packages are in [docs/CONTRACTS.md](docs/CONTRACTS.md). [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) shows how to add a
bot type, extractor, model provider, export format or source.

## 3. Core logic and algorithms

Paths in this section are relative to `backend/omniscrape/`.

### 3.1 Planning: from a sentence to a schema

`orchestration/prepare.py: prepare()` runs once per job, in a child process.

1. **Claim the job.** A compare-and-swap update from `queued` to `preparing` makes duplicate messages harmless.
2. **Inspect the sites.** One page per start domain, six sites at a time, at most 60 (`INSPECT_AT_ONCE`, `MAX_SITES_INSPECTED`).
   `detection/engine.py: inspect_site()` returns a `SiteProfile` with eight traits (`static_html`, `javascript_heavy`, `single_page_app`,
   `structured_data`, `api_backed`, `paginated`, `infinite_scroll`, `documents`), each with a confidence and evidence in words.
3. **Make the plan.** `planner/planner.py: make_plan()` uses `planner/rules.py` unless a language model is configured. The rules parse the
   sentence (`planner/parser.py`, `grammar.py`, `vocabulary.py`) into an entity and typed fields, and mark the fields that identify a record.
   When neither a name nor a code such as `symbol` or `sku` was asked for, a name field is added.
4. **Read limits from the sentence.** `planner/limits.py` picks up "up to 500 pages", "2 levels deep" and "export as CSV". Settings given explicitly win.
5. **Choose the bots.** `planner/assemble.py: choose_bots()` always takes Discovery and Validation and adds others for the requested data types
   and detected traits. A model never chooses bots.
6. **Create the crew.** `crew()` creates one bot per type, but up to four Discovery and four Browser bots that share out the sites of a
   multi-site job (`MAX_PER_TYPE`).

If every site is closed, missing or does not resolve, the job fails here with the reason of the first one.

### 3.2 The frontier

`orchestration/frontier.py` is the work queue inside a job. Each row of `crawl_targets` is one URL and one kind of work, unique per
`(job_id, kind, url_hash)`. That index is what prevents double visits across machines.

```mermaid
flowchart LR
    start(["Start URLs, sitemap"]) --> page
    page["page"] --> D["Discovery"]
    D -->|"links"| page
    D -->|"needs JavaScript"| render["render"] --> B["Browser"]
    B -->|"links"| page
    B -->|"JSON calls the page made"| apik["api"] --> A["API"]
    D -->|"JSON, XML, feeds"| apik
    A -->|"next page"| apik
    D & B -->|"PDF, DOCX, XLSX, CSV"| document["document"] --> O["Document"]
    D & B -->|"stored page"| structured["structured"] --> S["Structured data"]
    D & B -->|"stored page"| media["media"] --> M["Media metadata"]
    D & B & A & O & S & M -->|"raw records"| V["Validation"] --> done(["valid, invalid, duplicate"])
```

- **Lease.** `claim()` takes the best pending rows with `FOR UPDATE SKIP LOCKED`, for 180 s. The heartbeat extends leases while the bot lives.
- **Order.** Priority, then age. Start URLs have 100, the next page of a list that gave records 30, links `relevance() - depth`, where every
  hint word found in the address or link text adds 10, up to 30 (`orchestration/targets.py`).
- **Page limit.** Rows marked `metered` count once, when first attempted. A per-job advisory lock keeps parallel bots from overshooting.
  Rendering a page again, or reading its structured data, is not metered.
- **Equal shares.** In a job for several sites, each is entitled to `max_pages / sites`. What one site does not need goes to the others
  (`_parts_left()`, `_within_parts()`).
- **Settle.** `settle()` ends the lease in the same transaction that saves the results. If the lease was lost it raises `LeaseLost` and
  everything rolls back, so work is saved once or done again.

### 3.3 Fetching

`net/fetcher.py: SafeFetcher` is the only HTTP client. Scrapy schedules requests for the Discovery bot, but its download handler is
`SafeFetcher` and its own redirect, retry, cookie and robots middlewares are off (`engine/scrapy_engine.py`). For every request **and every redirect hop**:

1. `net/ssrf.py: SsrfGuard.check_url()` checks scheme, port, embedded credentials, literal addresses and local names.
2. The address must be in the crawl's scope: allowed domains and include or exclude patterns.
3. robots.txt by RFC 9309 (`net/robots.py`). A missing file allows everything. 429, 5xx or no answer allows nothing for now.
4. `net/ratelimit.py: DomainLimiter` asks a Lua script in Redis for a slot: pause since the last request, requests in flight, cool-down.
   All workers share these limits. If Redis fails, they hold within the process.
5. DNS is resolved at connect time, every address must be public, and the connection goes to exactly the address that was checked
   (`net/transport.py`), so DNS rebinding gains nothing.

Transient errors (timeout, connection, DNS server, 429, 5xx) are retried up to 3 times with exponential backoff and jitter. `Retry-After` is
honoured and slows the domain down for every worker. Cross-site redirects drop the caller's headers and credentials.

The Browser bot opens pages in headless Chromium behind `net/guard_proxy.py: GuardProxy`, which applies the same address checks to every
connection. It waits until the page is quiet, scrolls and presses "load more" buttons while new content appears, and notes same-host JSON
calls for the API bot.

### 3.4 From a page to records

`engine/pages.py: PageProcessor.process()` handles every HTML page, whether fetched or rendered.

- **Closed pages.** `extraction/restrictions.py: find_restriction()` recognises CAPTCHA, sign-in and paywall pages, including articles that the
  publisher marks with `isAccessibleForFree: false`. The target becomes `blocked` and nothing is extracted.
- **JavaScript.** A page that is empty without scripts, or that loads more on scroll, becomes a `render` target instead.
- **Repeats.** Pages with equal text (`content_hash`), or near-equal text (SimHash distance of 3 bits or less) plus a canonical link to the
  other one, are stored but not extracted again.
- **Incremental crawls** send `If-None-Match` and `If-Modified-Since`, and skip extraction for unchanged pages.

Custom fields are searched for in this order (`extraction/pipeline.py: extract_custom()`):

1. Selectors given in the schema (CSS or XPath)
2. Tables whose headers match the fields (`tables.py`, `schema_match.py: map_headers()`)
3. Repeated blocks (`repeated.py`): group siblings that look alike, turn facts at the same place into columns, score every column against every
   field by label, class name and value type, and keep the best group
4. The page itself as one record (`detail.py`)

`schema_match.py: judge()` gives each candidate a confidence from the share and strength of the fields found, or 0 when the evidence is too
thin. `is_another_kind()` rejects blocks that the page itself names as something else.

Other sources have their own readers: `apis.py` (JSON, NDJSON, XML, RSS, Atom, OpenAPI, with pagination), `documents.py` (PDF, DOCX, XLSX, PPTX,
CSV, TSV, text, Markdown), `structured.py` (JSON-LD, microdata, RDFa, OpenGraph, embedded JSON) and `media.py`.

Market pages often show a fall only as an arrow. `direction.py: mark_falls()` writes the minus sign back when the markup says "down" in words right
beside a percentage. Where only an unnamed icon stands there, the record lists the column in `_sign_unknown`.

### 3.5 Validation and deduplication

`bots/validation.py` works on `raw` records in batches of 200, using `extraction/validate.py`.

| Step | Rule |
|---|---|
| Normalize | Numbers, dates (ISO 8601, or `YYYY-MM`), phones, booleans, absolute URLs. A currency field keeps the printed text and gets `<field>_amount` and `<field>_currency` beside it; pay fields get `_min`, `_max`, `_currency` and `_period` |
| Separators | A single dot is a decimal point (`18.930` is 18.93) unless the currency groups thousands with dots (`120.000 €` is 120,000) |
| Signs, scales, units | `-$415` and `$ (39)` are negative, a review count of `(128)` is not. `5.2M`, `₹1.2 Cr` and `12,3 Mrd. €` are multiplied out, `120 m²` and `24 t` are not. The words of the field name decide what a letter or a bracket means. A bracket that stays unclear is reported as `suspicious` |
| Ranges and partial dates | Of `May 1-3, 2024` a field gets the first day, `end_date` and `deadline` get the last. A quarter or week becomes its first month or its Monday, with an `approximate_date` issue |
| Issues | `missing_required`, `wrong_type`, `unparsed_amount`, `ambiguous_date`, `approximate_date`, `suspicious`, `truncated`. Only `missing_required` makes a record `invalid` |
| Find candidates | `dedupe_keys()`: own URL, identity fields, SKU or ID, and a hash of the content, looked up through a GIN index |
| Compare | `conflicts()`: a different name, company, place, price or code keeps two records apart. Names are compared by words, codes letter by letter, so `KEY` and `KEYS` differ |
| Rows of one file | Equal rows of one CSV, TSV, Excel or JSON file are separate records when no identity field says otherwise (`separate_rows()`). If only a date identifies a row, the same day in another file is another record |
| Merge | `merge()` fills gaps. A detail page wins over the teaser that led to it. The other record becomes `duplicate` and points to the one kept |

### 3.6 Bot states and recovery

A person changes only `desired_state` (`run`, `pause`, `stop`). The bot and the scheduler make `status` follow.

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> starting: worker has a free slot
    starting --> running
    running --> idle: no work, slot is free again
    idle --> queued: scheduler sees new work
    running --> stopping: pause or stop
    stopping --> paused
    stopping --> stopped
    paused --> idle: resume
    running --> queued: worker shuts down
    running --> idle: crash, first 3 times
    running --> failed: crashed too often
    idle --> completed: job finished
```

| Failure | Handling |
|---|---|
| Target fails with a transient error | Pending again after 5 s, then 10 s. Three attempts, then `failed` with a class and advice (`errors.py`) |
| CAPTCHA, 401, 402, 403, 451, paywall | `blocked` at once, no retry |
| A site turns bots away five times in a row (`MAX_REFUSALS`) | Its remaining pages are skipped. One page that opens resets the count |
| Bot crashes, hangs or exceeds its memory limit | `worker/supervisor.py` kills the process group, returns the leases and restarts it up to 3 times |
| Worker disappears | The scheduler treats bots without a heartbeat for 30 s as crashed |
| An old process comes back | Each run has a random `run_token`. A process whose token was replaced stops without saving |
| Scheduler dies | The Redis leader lock expires after 10 s, and a standby or the restarted one continues |
| Redis is emptied | Messages for jobs, bots and exports that wait longer than 30 s are sent again |
| Job runs too long | It is stopped after `OMNI_MAX_JOB_SECONDS`. Results so far are kept |

### 3.7 Language model (optional)

Off by default. Providers live in `llm/providers/`: `ollama`, `openai_compatible` and `gemini`. A model is used for two things:

- **The plan.** If the call fails or the answer does not fit the JSON schema after one repair attempt, the rules take over and the job says so.
- **Pages where the rules find no record with a confidence of 0.6.** `llm/extract.py` asks for CSS selectors once per page template, tests them locally and
  reuses them. If that fails, the model copies values from the text, and values that are not on the page are dropped (`llm/grounding.py`).

Page text is passed as data. The model has no tools, and calls are capped per job (`OMNI_LLM_MAX_CALLS_PER_JOB`).

## 4. Repository structure

```text
.
├── docker-compose.yml          Seven services, hardened and with memory limits
├── Makefile                    Every command for running and developing
├── .env.example                Every setting with its default
├── backend/
│   ├── Dockerfile              Two images: api (also scheduler, migrate) and worker (with Chromium)
│   ├── pyproject.toml          Dependencies, Ruff and pytest settings
│   ├── requirements.lock       Pinned with hashes, used by the image build
│   ├── migrations/             Alembic
│   ├── omniscrape/
│   │   ├── cli.py              Entry point of every process
│   │   ├── config.py           All settings (Pydantic)
│   │   ├── contracts.py        Types that cross package boundaries: JobConfig, SchemaSpec, ExtractionPlan ...
│   │   ├── enums.py, errors.py Shared vocabulary, error classes and the advice shown for each
│   │   ├── schemas.py          API request and response models
│   │   ├── api/                Routes, sign-in, origin checks, WebSocket
│   │   ├── orchestration/      prepare, frontier, scheduler, service, events, storage
│   │   ├── worker/             Slots, child processes, limits, shutdown
│   │   ├── bots/               The seven bot types, their work loop and runtime
│   │   ├── engine/             Scrapy adapter, Chromium session, page processing
│   │   ├── net/                SSRF guard, robots.txt, rate limits, fetcher, guard proxy, URLs
│   │   ├── detection/          Site profile
│   │   ├── planner/            Sentence to plan
│   │   ├── llm/                Optional model providers and model-based extraction
│   │   ├── extraction/         Pages, documents, APIs to records. No network, no database
│   │   ├── export/             Record queries and file writers
│   │   ├── security/           Passwords, tokens, encryption, audit log
│   │   ├── sources/            Catalog of 54 finance sources and the live check
│   │   └── db/                 SQLAlchemy models and sessions
│   └── tests/
│       ├── unit/               No services needed
│       ├── integration/        PostgreSQL, Redis and Chromium
│       └── testsite/           Local website with the difficult cases
├── frontend/src/
│   ├── pages/                  One file per route
│   ├── features/               Crawl form, jobs, bots, logs, records, exports, sources, settings
│   ├── components/             Shell and UI primitives
│   ├── hooks/, lib/            API client, types, WebSocket, form logic
│   └── index.css               Every colour, size and radius
├── rust/omniscrape_core/       URL normalization, hashing, SimHash, link extraction
├── scripts/                    Setup, dev, backup, restore, report, checks
├── docs/                       Architecture, API, contracts, deployment, images
└── .github/workflows/ci.yml    Lint, tests, image build and smoke test
```

## 5. Tech stack and key dependencies

| Technology | Used for | Why |
|---|---|---|
| Python 3.12, FastAPI, Pydantic 2 | API, configuration, contracts | One set of typed models for settings, requests and data between packages |
| PostgreSQL 17, SQLAlchemy 2 async, psycopg 3, Alembic | Storage and frontier | `SKIP LOCKED` leases, JSONB records, GIN indexes for deduplication and filters |
| Redis 8, Dramatiq | Messages, events, rate limits | Dramatiq acknowledges after the work and requeues messages of vanished workers. Lua scripts make limits atomic |
| Scrapy 2.20+ | Request scheduling in the Discovery bot | Runs on the bot's asyncio loop without a Twisted reactor |
| Playwright, Chromium | Pages that need JavaScript | Headless shell only, behind the guard proxy |
| httpx, httpcore, Protego, tldextract | Fetching | A custom transport pins checked addresses. RFC 9309 rules. Registrable domains |
| selectolax, lxml, Beautiful Soup, trafilatura | HTML | Fast scans, XPath and structure, irregular tables, article text |
| pdfplumber, python-docx, openpyxl, python-pptx | Documents | Text and tables with positions |
| dateparser, defusedxml, Pillow, mutagen | Values and metadata | Uncommon date formats, XML without entities, image and audio details |
| argon2-cffi, PyJWT, cryptography | Accounts and credentials | Argon2id, signed sessions, AES-256-GCM at rest |
| Rust, PyO3 | `rust/omniscrape_core` | These functions run on every link of every page. A Python version with the same output is always there |
| React 19, TypeScript, Vite, Tailwind CSS 4, Radix UI, TanStack Query and Table, Recharts | Dashboard | Server state in one cache that WebSocket events patch in place |
| Docker Compose, nginx | Deployment | One command, amd64 and arm64 |

## 6. Data models, API and CLI

### Tables

Defined in [`db/models.py`](backend/omniscrape/db/models.py). Rows that belong to a job are deleted with it.

| Table | Holds | Worth knowing |
|---|---|---|
| `users` | Accounts | `role` is `admin` or `member`. Raising `token_version` signs out every session |
| `scraping_projects` | Groups of jobs | Incremental crawls compare within a project |
| `extraction_schemas` | Saved schemas | JSONB in the shape of `SchemaSpec` |
| `credentials` | API keys and logins you are authorized to use | Secret encrypted, bound to one domain, never returned by the API |
| `scraping_jobs` | One crawl | `config`, `plan`, `status`, `desired_state`, `priority` 0 (urgent) to 9 |
| `bots`, `bot_assignments` | Bots of a job and what they work on | `run_token` fences off replaced processes |
| `crawl_targets` | The frontier | Unique on `(job_id, kind, url_hash)`, partial index for claims |
| `crawled_pages` | Every page read | Hashes, headers, metadata, `blob_key` of the stored body |
| `extracted_records` | Results | `data`, `raw_data`, `issues`, `method`, `confidence`, `source_url`, `dedupe_keys`, `duplicate_of` |
| `job_logs`, `bot_metrics` | Live log and samples every 5 s | |
| `export_jobs` | Exports and their files | |
| `website_profiles` | Inspection result per site | |
| `workers`, `audit_logs` | Worker heartbeats, actions that matter | |

Bodies of pages and exports are files on the storage volume. Pages are gzipped and named after their content, so equal pages are stored once.

### Job configuration

`config` in `POST /jobs` (`contracts.py: JobConfig`). Server ceilings are applied on top.

| Field | Default | Meaning |
|---|---|---|
| `start_urls` | required | 1 to 50 addresses |
| `max_pages`, `max_depth` | 100, 3 | |
| `allowed_domains` | start hosts | Subdomains are included |
| `include_patterns`, `exclude_patterns` | none | Globs, or `re:<regex>` |
| `crawl_delay_seconds`, `max_concurrency` | 0.5, 4 | Per domain |
| `page_timeout_seconds` | 30 | |
| `render` | `auto` | `auto`, `always`, `never` |
| `follow_links`, `use_sitemap` | true | |
| `incremental` | false | Skip pages unchanged since the project's last crawl |
| `probe_media` | false | Read the first 128 KB of media files for size and tags |
| `max_scrolls` | 10 | |
| `bot_types`, `data_types` | chosen automatically | Data types: `custom`, `articles`, `tables`, `structured`, `comments`, `media`, `documents`, `api` |
| `extraction_schema` | from the instruction | `entity`, `item_selector`, and `fields` with `name`, `type`, `selector`, `attribute`, `required`, `identity` |
| `credential_id` | none | |
| `identity` | none | Sent as the User-Agent. Needs an email address or web page; browser and crawler names are refused |
| `output_format`, `export_on_finish` | `json`, false | |

### REST API

Base path `/api/v1`. **Auth:** the `omni_session` cookie set by `/auth/login`, or `Authorization: Bearer <token>` from `/auth/token`. All endpoints need it
except the ones marked public. Resources are scoped to their owner, and somebody else's id answers 404. Lists take `limit` (50, at most 500) and
`offset`. Interactive documentation is at `/api/docs`, and [docs/API.md](docs/API.md) lists parameters and response shapes.

| Method and path | Purpose |
|---|---|
| GET `/auth/status`, POST `/auth/register` `/auth/login` `/auth/token` `/auth/logout` | Accounts and sessions (public) |
| GET `/overview?range=24h\|7d\|30d` | Totals, activity, recent jobs |
| GET POST `/projects`, PATCH DELETE `/projects/{id}` | Projects |
| GET POST `/schemas`, PUT DELETE `/schemas/{id}` | Saved schemas |
| GET POST `/credentials`, DELETE `/credentials/{id}` | Credentials |
| GET `/sources`, POST `/sources/check` | Source catalog, live check of one address |
| POST `/inspect` `{url, instruction}` | Site profile and proposed plan, nothing is stored |
| POST `/jobs` `{instruction, config, name?, project_id?, schema_id?, priority?}` | Start a crawl |
| GET `/jobs`, GET DELETE `/jobs/{id}` | List, read, delete |
| POST `/jobs/{id}/pause` `/resume` `/stop` `/rerun` | Control |
| GET `/jobs/{id}/bots` `/logs` `/sites` `/pages` `/targets` `/failures` `/profiles` `/metrics` | Details of a job |
| GET `/bot-types`, GET `/bots`, GET PATCH `/bots/{id}`, GET `/bots/{id}/metrics`, POST `/bots/{id}/pause` `/resume` `/stop` | Bots |
| GET `/records`, GET `/records/facets`, GET DELETE `/records/{id}` | Results with search, filters and sorting |
| GET `/export-formats`, GET POST `/exports`, GET `/exports/{id}/download`, DELETE `/exports/{id}` | Exports |
| GET `/system`, POST `/system/llm-test` (admin), GET `/audit-logs` | Operations |
| WebSocket `/ws` | `job.updated`, `bot.updated`, `log`, `record.created`, `export.updated` |
| GET `/health` (no prefix) | 200, or 503 when PostgreSQL or Redis is unreachable (public) |

### Export formats

`csv`, `json`, `jsonl`, `xlsx`, `sqlite`, `postgres` (a `.sql` file for `psql`) and `postgres_table` (writes into the database in
`OMNI_EXPORT_POSTGRES_URL`). Nested values become dotted columns in the tabular formats.

### Command line

`omniscrape <command>`, or inside Docker `docker compose exec api omniscrape <command>`:

| Command | Options | Does |
|---|---|---|
| `api` | `--host` `--port` `--reload` | Serve the API |
| `worker` | `--slots` | Run bots, planning and exports |
| `scheduler` | | Run the scheduler |
| `migrate` | `--revision` | Upgrade the schema, `head` by default |
| `dev` | `--port` | API, worker and scheduler together |
| `check-sources` | `--only ids` `--identity "Name you@example.com"` | Read every catalog preset once, for real |
| `create-user EMAIL` | `--admin` `--password` | Add an account while registration is closed |
| `reset-password EMAIL` | `--password` | New password, signs out all sessions |

## 7. Engineering decisions and trade-offs

| Decision | Reason | Cost |
|---|---|---|
| URLs are leased rows in PostgreSQL, not messages in a broker | Pause, resume, exact page limits and crash recovery come from the data. Results and lease end in one transaction | More database load per page than a Redis list |
| One child process per bot | A leak, crash or kill hits one bot. Memory limits can be enforced from outside | About 150 to 250 MB per bot, and a few seconds to start |
| Idle bots exit and free their slot | A job with seven bots runs on a worker with two slots | Bots start again when work appears |
| Scrapy without its own downloader | One place decides where and how fast to connect, redirects included | Scrapy extensions that touch downloads have no effect |
| Rules first, language model optional | Works without a key, costs nothing per page, same input gives the same plan | Sentences must be English and name the fields |
| Chromium behind a local proxy | Subresources and redirects pass the same address checks as plain requests | Every browser byte is relayed by Python |
| Validation is a bot of its own | Deduplication sees the records of all bots, and slow checks never hold up fetching | Records are briefly `raw` |
| Limits per registrable domain in Redis | Several workers together stay polite to one site | Adding workers does not make one site faster |
| Python's own `json` module for everything that comes from a website (`jsonable.py`) | It is memory-safe. orjson is faster, but had [unfixed memory errors](https://www.cve.org/CVERecord?id=CVE-2026-111186) in December 2026 | About 0.1 s more for a 6 MB response |
| Rust module with a Python twin | Speed where it runs per link, and no build tools needed to develop | Two implementations. CI runs the unit tests against both |
| Read-only containers, no capabilities, custom seccomp profile for Chromium | Chromium keeps its sandbox inside Docker | Four extra system calls allowed in the worker, see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#chromiums-sandbox) |

## 8. Setup, configuration and usage

### Run with Docker

Docker with Compose 2.24 or newer (Docker Desktop, OrbStack or Docker Engine), about 4 GB of free memory, amd64 or arm64.

```sh
make up        # build and start, http://localhost:8080
make check     # read every open source of the catalog once and print what came back
make logs      # follow the logs, or one service: make logs S=worker
make down      # stop, data is kept
make backup    # database and files to backups/<time>/
```

`make` alone lists all commands. Delete everything, data included, with `docker compose down --volumes`.

### Use the dashboard

1. **New crawl.** Paste one or more addresses and say what you want. **Inspect site first** shows what kind of site it is and the plan before anything
   runs. Paste the front page of a site from the catalog and its API or feed is read instead, unless you switch that off.

   ![New crawl with the site profile and the proposed plan](docs/images/new-crawl.png)

2. **Watch it.** The job page shows bots, log, queue and failures live. Pause, resume or stop the job or a single bot. A job for several sites has a
   **Sites** tab with what became of each.
3. **Results.** Search, filter, choose columns, open a record to see its source page and method, then **Export**.

   ![503 companies in the results table](docs/images/results.png)

4. **Sources.** 54 finance sites with the permitted way into each. **Check** reads the source for real, **Use** opens a crawl that is already filled in.

   ![Source catalog](docs/images/sources.png)

5. **Overview.** Totals for the last day, week or month.

   ![Overview](docs/images/overview.png)

The pictures show real crawls of public data: CSV files from [github.com/datasets](https://github.com/datasets) and the npm registry.

SEC EDGAR only answers requests that say who is asking, so fill in **Who is asking**. FRED, FINRA and Crunchbase need your own key, saved under
Settings, Credentials.

You are responsible for what you collect: the site's terms, copyright, data protection law, and licences for market data.

### Use the API

```sh
API=http://localhost:8080/api/v1
TOKEN=$(curl -s $API/auth/token -H 'Content-Type: application/json' \
  -d '{"email": "you@example.com", "password": "your password"}' | jq -r .access_token)
AUTH="Authorization: Bearer $TOKEN"

JOB=$(curl -s $API/jobs -H "$AUTH" -H 'Content-Type: application/json' -d '{
  "instruction": "Get symbol, security, sector, headquarters and founded for every company. Export as CSV.",
  "config": {"start_urls": ["https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"]}
}' | jq -r .id)

curl -s $API/jobs/$JOB -H "$AUTH" | jq '{status, pages_crawled, record_counts}'
curl -s "$API/records?job_id=$JOB&status=valid&limit=5" -H "$AUTH" | jq '.items[].data'

# once the job has completed
EXPORT=$(curl -s "$API/exports?job_id=$JOB" -H "$AUTH" | jq -r '.items[0].id')
curl -s $API/exports/$EXPORT/download -H "$AUTH" -o companies.csv
```

### Develop

Python 3.12+, Node 22+, Docker for PostgreSQL and Redis, and optionally Rust.

```sh
make install   # .venv, Chromium, frontend packages, and the Rust extension when Rust is installed
make dev       # API, worker, scheduler and frontend with reload, http://localhost:5173
```

### Configuration

`make env` copies `.env.example` to `.env` and fills in the two secrets. Run `make up` after a change. The tables match `config.py` and
`docker-compose.yml`, and `scripts/check_env_example.py` fails in CI when `.env.example` does not.

**Required**

| Variable | Default | Purpose |
|---|---|---|
| `OMNI_SECRET_KEY` | none | At least 32 characters. Signs sessions and encrypts credentials. `make env` writes it |
| `POSTGRES_PASSWORD` | none | Password of the bundled database, only with Docker Compose. `make env` writes it |

**Docker Compose only** (all optional)

| Variable | Default | Purpose |
|---|---|---|
| `OMNI_HTTP_PORT` | `8080` | Port of the dashboard on 127.0.0.1 |
| `OMNI_VERSION` | `local` | Image tag |
| `OMNI_WORKERS` | `1` | Worker containers |
| `OMNI_WORKER_MEMORY`, `OMNI_API_MEMORY`, `OMNI_POSTGRES_MEMORY` | `4g`, `1g`, `1g` | Memory limits |
| `OMNI_POSTGRES_CONNECTIONS` | `300` | Plan 12 for every bot slot, plus 50 |
| `OMNI_WORKER_STOP_GRACE` | `60s` | How long Docker waits for a stopping worker |

**Application** (all optional)

| Variable | Default | Purpose |
|---|---|---|
| `OMNI_ENVIRONMENT` | `development` | `development`, `test` or `production`. Production refuses `OMNI_SSRF_ALLOW_HOSTS` |
| `OMNI_LOG_LEVEL`, `OMNI_LOG_JSON` | `INFO`, `false` | |
| `OMNI_DATABASE_URL` | `postgresql+psycopg://omniscrape:omniscrape@localhost:5432/omniscrape` | Set by Compose |
| `OMNI_REDIS_URL` | `redis://localhost:6379/0` | Set by Compose |
| `OMNI_STORAGE_DIR` | `./storage` | Pages and exports, shared by API and workers. Set by Compose |
| `OMNI_ALLOW_REGISTRATION` | `false` | Let others create accounts. The first account always can |
| `OMNI_SESSION_TTL_HOURS` | `24` | 1 to 720 |
| `OMNI_COOKIE_SECURE` | `false` | Set to `true` behind HTTPS |
| `OMNI_CORS_ORIGINS` | `http://localhost:5173,http://localhost:8080` | Other origins that may call the API |
| `OMNI_USER_AGENT` | `OmniscrapeBot/0.1 (+https://example.com/bot)` | How bots introduce themselves. Put your own contact in it |
| `OMNI_MIN_CRAWL_DELAY_SECONDS` | `0.25` | Shortest pause between two requests to one domain |
| `OMNI_MAX_DOMAIN_CONCURRENCY` | `8` | Requests to one domain at a time, all workers together |
| `OMNI_ROBOTS_OVERRIDE_DOMAINS` | empty | Domains you own where robots.txt is not applied |
| `OMNI_DOCUMENTED_API_HOSTS` | see below | API hosts for which robots.txt is not consulted |
| `OMNI_SSRF_ALLOW_HOSTS` | empty | Private hosts that bots may reach, for tests |
| `OMNI_ALLOWED_PORTS` | `80,443,8080,8443` | |
| `OMNI_REQUEST_TIMEOUT_SECONDS`, `OMNI_MAX_RETRIES`, `OMNI_MAX_REDIRECTS` | `30`, `3`, `8` | One request |
| `OMNI_MAX_PAGE_BYTES`, `OMNI_MAX_DOCUMENT_BYTES` | `10485760`, `52428800` | Download limits |
| `OMNI_MAX_PAGES_PER_JOB`, `OMNI_MAX_DEPTH`, `OMNI_MAX_JOB_SECONDS` | `10000`, `20`, `21600` | Ceilings for every job |
| `OMNI_WORKER_SLOTS` | `8` | Bots per worker |
| `OMNI_BOT_MEMORY_LIMIT_MB`, `OMNI_BROWSER_MEMORY_LIMIT_MB` | `1024`, `3072` | A bot over its limit is ended and restarted |
| `OMNI_STOP_GRACE_SECONDS` | `10` | Time a stopping bot has to finish |
| `OMNI_BOT_STALE_SECONDS`, `OMNI_BOT_MAX_RESTARTS` | `30`, `3` | When a silent bot counts as lost, and how often it is restarted |
| `OMNI_TARGET_LEASE_SECONDS`, `OMNI_TARGET_MAX_ATTEMPTS` | `180`, `3` | Lease time and attempts per address |
| `OMNI_BOT_HEARTBEAT_SECONDS`, `OMNI_SCHEDULER_INTERVAL_SECONDS` | `1`, `1` | |
| `OMNI_BOT_IDLE_EXIT_SECONDS`, `OMNI_BOT_IDLE_MAX_SECONDS` | `4`, `30` | An idle bot leaves after the first when another waits for the slot, and after the second in any case |
| `OMNI_BROWSER_SANDBOX` | `true` | Chromium's own sandbox |
| `OMNI_BROWSER_EXECUTABLE` | empty | Another Chromium or Chrome |
| `OMNI_MAX_SCROLLS` | `25` | Ceiling for scroll steps, up to 200 |
| `OMNI_LLM_PROVIDER` | `none` | `none`, `ollama`, `openai_compatible` or `gemini` |
| `OMNI_LLM_MODEL`, `OMNI_LLM_BASE_URL`, `OMNI_LLM_API_KEY` | empty | Model name, address (empty means the provider's own), key |
| `OMNI_LLM_TIMEOUT_SECONDS`, `OMNI_LLM_MAX_CALLS_PER_JOB`, `OMNI_LLM_MAX_INPUT_CHARS` | `60`, `50`, `48000` | |
| `OMNI_EXPORT_POSTGRES_URL` | empty | Database for the `postgres_table` export. Empty turns it off |

`OMNI_DOCUMENTED_API_HOSTS` replaces this built-in list: `data.sec.gov`, `api.stlouisfed.org`, `api.fiscaldata.treasury.gov`, `api.coingecko.com`,
`data-api.binance.vision`, `api.exchange.coinbase.com`, `api.finra.org`, `api.crunchbase.com`. Their owners publish documentation for programs, and
robots.txt is about crawling pages. Rate limits still apply.

For a model that runs on the same machine:

```sh
OMNI_LLM_PROVIDER=ollama
OMNI_LLM_MODEL=llama3.1
OMNI_LLM_BASE_URL=http://host.docker.internal:11434
```

### Deployment

[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) covers the production checklist, HTTPS, scaling, backup and restore, upgrades, changing secrets and common
start-up errors.

## 9. Testing and verification

```sh
make test                          # backend, Rust and frontend
make lint                          # Ruff, .env.example, Clippy, ESLint, TypeScript, Compose file
scripts/dev.sh test -k robots      # part of the backend tests
python scripts/smoke_test.py       # against a fresh running stack; creates an account and two jobs
```

`make test` starts PostgreSQL and Redis in Docker, apart from the data of `make up`. To use your own, set `OMNI_TEST_DATABASE_URL` and
`OMNI_TEST_REDIS_URL`. Without them, plain `pytest` skips the integration tests.

| Suite | Covers |
|---|---|
| `backend/tests/unit` | Extraction, planner sentences, detection, SSRF, robots.txt, rate limits, guard proxy, model providers against local fake servers |
| `backend/tests/integration` | API, frontier, orchestration, exports, accounts, and end-to-end crawls with real bots and Chromium |
| `backend/tests/testsite` | The website they crawl: broken HTML, endless scrolling, slow and failing answers, CAPTCHA, sign-in and paywall pages, redirects to private addresses, documents. No test touches the internet |
| `rust/omniscrape_core` | Unit tests of the native module. `tests/unit/test_net_urls.py` compares it with the Python version |
| `frontend/src/**/*.test.ts(x)` | Form logic, formatting, URL parsing, live updates, sign-in |

CI (`.github/workflows/ci.yml`) runs all of this, repeats the unit tests without the Rust module, then builds the images on amd64 and arm64, starts the
stack and runs the smoke test.

`make check` tests the live sources. It is not part of CI, because it depends on other people's servers.

## 10. Known limitations and future work

- **Conditions in a sentence are not applied.** "in Berlin" or "above 50,000" produces a warning in the plan. Filter the results afterwards.
- **One kind of record per job.** A second entity in the sentence is named in a warning and left out.
- **English sentences** when no language model is configured.
- **Size limits per source:** 3,000 repeated blocks per page, 20,000 rows per table, file or API response, 100 tables per page.
- **No text recognition.** Scanned PDFs are listed with their metadata, but without text.
- **No legacy Office files.** `.doc`, `.xls` and `.ppt` are rejected with a hint to convert them.
- **Interaction stops at scrolling and "load more".** Closed tabs, other clicks and canvas drawings are not read.
- **No schedules.** A crawl starts when somebody starts it. `POST /jobs/{id}/rerun` with `incremental` can be called from cron.
- **No retention policy.** Data stays until its job is deleted.
- **No user management in the dashboard.** Accounts are added and reset on the command line.
- **Workers on several machines** need a shared storage folder that `docker-compose.yml` does not set up.
- **The interactive API documentation** loads Swagger UI from cdn.jsdelivr.net, so it needs internet access.
- **Many market data sites rule out automated collection.** The catalog says so for each, and such sites give little or nothing.
