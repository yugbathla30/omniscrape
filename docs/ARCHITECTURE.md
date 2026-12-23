# Architecture

OMNISCRAPE is one Python code base that runs as several processes, a React dashboard, PostgreSQL and Redis. This page explains
who does what, how work moves, what happens when something breaks, and where to add things.
[CONTRACTS.md](CONTRACTS.md) has the interfaces between modules, [API.md](API.md) the HTTP and WebSocket API and
[DEPLOYMENT.md](DEPLOYMENT.md) how to run it.

## Components

```mermaid
flowchart LR
    browser([Browser]) -->|HTTP, WebSocket| nginx[frontend<br/>nginx + React files]
    nginx -->|/api| api[api<br/>FastAPI]
    api --> pg[(PostgreSQL)]
    api <-->|queue, events, sign-in limits| redis[(Redis)]
    scheduler[scheduler] --> pg
    scheduler <-->|leader lock, queue| redis
    subgraph worker [worker, any number]
        supervisor[supervisor] --> bot1[bot process]
        supervisor --> bot2[bot process + Chromium]
        supervisor --> task[planning or export process]
    end
    redis -->|messages| supervisor
    bot1 & bot2 & task --> pg
    bot1 & bot2 -->|rate limits, events| redis
    bot1 & bot2 & task <--> files[/storage volume/]
    api --> files
    bot1 & bot2 & task -->|SSRF guard| web((Websites))
```

| Process | Command | Job | How many |
|---|---|---|---|
| api | `omniscrape api` | REST and WebSocket API, accounts, site inspection before a job starts | one or more |
| worker | `omniscrape worker` | Runs bots, planning and exports, each in a child process | as many as you need |
| scheduler | `omniscrape scheduler` | Wakes bots that have work, recovers from crashes, finishes jobs | one leads, extra ones stand by |
| migrate | `omniscrape migrate` | Brings the database schema up to date, then exits | runs once per start |
| frontend | nginx | Serves the dashboard and passes `/api` on | one |

PostgreSQL is the source of truth for everything: jobs, bots, the work queue inside a job, pages, records and logs. Redis carries
messages, live events and rate limits. Losing Redis loses no results: the scheduler sends the messages again from what the
database says.

Large things are files. Pages are stored compressed and named after their content, so the same page is stored once.

## Modules

| Package (`backend/omniscrape/`) | What it does |
|---|---|
| `api` | Routes, sign-in, origin checks, live updates |
| `orchestration` | Creating and controlling jobs, planning run (`prepare`), scheduler, work queue (`frontier`), events, file storage |
| `worker` | Slots, child processes, limits, shutdown |
| `bots` | The seven bot types, their shared work loop and the process they run in |
| `engine` | Scrapy without its own downloader, Chromium through Playwright, and what happens to a fetched page |
| `net` | The only way out: SSRF guard, robots.txt, rate limits, fetcher, the proxy Chromium runs behind. URL functions have a Rust version |
| `detection` | What kind of site is this, and which strategy fits |
| `planner`, `llm` | From an instruction to fields, bots and data types. Rules first, a language model when one is configured |
| `extraction` | Pages, documents, APIs, structured data and media to records. No network, no database |
| `export` | Record queries and file formats |
| `security` | Passwords, sessions, encryption of credentials, audit log |
| `sources` | The catalog of finance sources with their presets, and the check that reads one for real (`omniscrape check-sources`) |

`rust/omniscrape_core` holds URL normalization, hashing, SimHash and link extraction. The same functions exist in Python, and
`omniscrape.net.urls.NATIVE` tells which version is in use.

## From instruction to records

1. `POST /jobs` stores the job as `queued` and sends a `prepare` message.
2. A worker takes it and starts a planning process. It opens one page per start domain, builds a site profile, reads
   robots.txt and the sitemaps, and turns the instruction into a plan: fields, data types and bots.
3. In one transaction it creates the bots, their assignments and the first rows in `crawl_targets`. The job is now `running`.
4. Each bot is a message in one of three queues (high, normal, low priority). A worker with a free slot claims the bot and starts
   its process.
5. The bot leases rows of the kinds it handles, works on them, and saves the results, new rows and the finished row in one
   transaction.
6. When every row is settled and every record is validated, the scheduler finishes the job and starts the export if one was
   asked for.

The rows in `crawl_targets` are how bots hand work to each other:

```mermaid
flowchart LR
    start([Start URLs, sitemap]) --> page
    page[page] --> D[Discovery]
    D -->|links| page
    D -->|needs JavaScript| render[render] --> B[Browser]
    B -->|links| page
    B -->|JSON calls the page made| apik[api] --> A[API]
    D -->|JSON, XML, feeds| apik
    A -->|next page| apik
    D & B -->|PDF, DOCX, XLSX, CSV| document[document] --> O[Document]
    D & B -->|stored page| structured[structured] --> S[Structured data]
    D & B -->|stored page| media[media] --> M[Media]
    D & B & A & O & S & M -->|raw records| V[Validation] --> done([valid, invalid, duplicate])
```

Structured data and Media read pages that are already stored, so a page is downloaded once however many bots look at it.

A row is unique per job, kind and URL. That one index is what prevents duplicate visits, even with bots on several machines.

A job for several sites gives each an equal part of the page limit. A site that has had its part waits until the others have had theirs or
have nothing left to read (`frontier.claim`). At most four Discovery and four Browser bots share out the sites, so that none is stuck behind
a long line of bots.

The page limit counts rows marked `metered`. Work on a page that was already counted, such as rendering it again or reading its
structured data, is not.

Records have to be of the kind that was asked for. Pages say in many places what they list: class names, addresses, schema.org types, feed
titles. When these name something else, a record needs clear evidence of its own to be kept (`is_another_kind` and `judge` in
`extraction/schema_match.py`). When the address given is itself a feed or an endpoint, its entries are read before any other link and the
site's sitemap is left out. A data address that a site merely advertises, such as a news feed in the footer, is read only when it
fits the request (`endpoint_wanted` in `orchestration/targets.py`).

Market pages often show a fall only as an arrow. `extraction/direction.py` writes the minus sign back where the markup says "down" in
words. Where only an icon stands beside the number, the record lists the column in `_sign_unknown` instead of pretending to know.

Two records are merged when they share an identity field and nothing contradicts it. Names are compared by their words, codes such as ticker
symbols letter by letter. Rows of one CSV, Excel or JSON file that name nothing stay separate even when their content is equal, and when
only a date identifies a row, the same day in another file is another record (`dedupe_keys`, `conflicts` and `separate_rows` in
`extraction/validate.py`).

An article that its publisher marks as not free, wholly or in part, is reported as a paywall even when the text was delivered.

Limits and formats in the instruction ("up to 500 pages", "export as CSV") are read by `planner/limits.py` when the job is created. They
apply to every setting that the request doesn't name itself.

## Life of a bot

`desired_state` is what a person asked for (`run`, `pause`, `stop`). `status` is what the bot does now. Buttons only change
the first; the bot and the scheduler make the second follow.

```mermaid
stateDiagram-v2
    [*] --> queued: created with the job
    queued --> starting: a worker has a free slot
    starting --> running: process is up
    running --> idle: no work for a few seconds, slot is free again
    idle --> queued: scheduler sees new work
    running --> stopping: pause or stop was asked for
    stopping --> paused
    stopping --> stopped
    paused --> idle: resume
    queued --> paused: pause
    idle --> paused: pause
    running --> queued: worker shuts down
    running --> idle: crash, the first 3 times
    running --> failed: crashed too often
    idle --> completed: job finished
    stopped --> [*]
    completed --> [*]
    failed --> [*]
```

An idle bot has no process and costs nothing. That is why a job can have seven bots on a worker with two slots. A bot without work
leaves after 4 s when another one waits for its slot, and after 30 s in any case.

Every run of a bot has a random `run_token`. All writes of the process name it, so when a bot was declared dead and started
elsewhere, the old process finds its token gone and stops without saving anything (`fenced` in the code).

## When something breaks

| What happens | Who notices | What follows |
|---|---|---|
| A request times out, gets a 5xx or a 429 | the fetcher | Retry with exponential backoff and jitter. `Retry-After` is honoured and slows the whole domain down on every worker |
| It still fails | the bot | The row goes back to pending with a later start time, three attempts in all (`OMNI_TARGET_MAX_ATTEMPTS`), then `failed` with a class and advice |
| CAPTCHA, refusal (403), sign-in or paywall | the bot | The row becomes `blocked`. Nothing tries to get around it |
| The same site turns bots away five times in a row | all bots of the job together | Its other pages are skipped and the log says so. One page that opens starts the count over |
| A bot process crashes, hangs or uses too much memory | its supervisor | The process group is killed, leases are given back, the bot starts again up to 3 times (`OMNI_BOT_MAX_RESTARTS`), then `failed`. The job goes on without it |
| A worker disappears | the scheduler | Bots without a heartbeat for 30 s (`OMNI_BOT_STALE_SECONDS`) are treated like crashed ones and continue on another worker |
| A worker is asked to stop | the worker | Bots finish the page they are on, give back the rest and go to the back of the queue |
| The scheduler dies | a standby, or its restart | The leader lock expires after 10 s. Every decision is made from the database, so nothing has to be handed over |
| Redis is emptied | the scheduler | Jobs, bots and exports that wait for longer than 30 s get a new message. Two messages for one bot are harmless, because only one claim succeeds |
| PostgreSQL is away for a moment | everyone | Heartbeats and scheduler rounds are skipped and tried again |

A lease that is not renewed expires after three minutes. Because results and the end of the lease are one transaction, work is
either saved once or done again. It is never half saved or saved twice.

## Trust boundaries

Bots say who they are. `OMNI_USER_AGENT` is sent everywhere, unless a job declares its own identity, as SEC EDGAR asks for. An identity
needs an email address or a web page, and names of browsers and other crawlers are refused (`check_identity` in `contracts.py`).

robots.txt is always obeyed for pages. It isn't consulted for the hosts in `OMNI_DOCUMENTED_API_HOSTS`, which exist to serve programs
under published documentation, and for domains in `OMNI_ROBOTS_OVERRIDE_DOMAINS`, which you own.

Four kinds of input are treated as hostile, and each has one place that deals with it:

- **Addresses.** Every request goes through `net.SafeFetcher`, or for Chromium through `net.GuardProxy`. Both resolve the name,
  refuse private, local, reserved and metadata addresses, and connect to exactly the address that was checked, so a name that
  changes between check and use gains nothing. Each redirect starts over. Credentials are only sent to the domain they were saved for.
- **Content.** Pages and documents are read in child processes with memory limits, no core dumps and a timeout. Chromium has its
  own sandbox on top. XML is read without external entities.
- **Instructions inside pages.** Page text that goes to a language model is data. The model can only answer with JSON that fits the
  schema, and it has no tools.
- **People.** Everything belongs to a user, and somebody else's id is answered with 404. Writes with a session cookie need an allowed
  `Origin`. Sign-ins are limited per account and address. Actions that matter are in the audit log.

Secrets: `OMNI_SECRET_KEY` is never used directly. Session signing and credential encryption (AES-256-GCM) have separate keys derived
from it. Stored credentials are never sent back by the API.

The SSRF guard does not apply to addresses that an administrator configures: PostgreSQL, Redis, the export database and the
language model.

## Look of the dashboard

`frontend/src/index.css` holds every colour, size and radius. Five colours carry the meaning, always as flat fields with dark text on
them and always next to a word or an icon:

| Colour | Hex | Means |
|---|---|---|
| Cerulean | `#4281a4` | Work in progress, pages read, the current choice |
| Wheat | `#ead2ac` | What has been collected, and the main button |
| Cool steel | `#9cafb7` | Waiting |
| Desert sand | `#e6b89c` | Needs a look: paused, closed to bots |
| Sweet salmon | `#fe938c` | Failed |

Text on cerulean has to be `--ink`; white falls short of 4.5 to 1 there. Blue text uses `--sky`. Headings and figures are set in Funnel
Display, everything else in Funnel Sans; both are bundled, so nothing is loaded from elsewhere.

## Adding things

### A bot type

1. Add its name to `BotType` in `enums.py`. It is stored as text, so no migration is needed.
2. Write a class in `bots/`:

   ```python
   @register(type="changelog", label="Changelog", description="Reads release notes", consumes=("changelog",), uses_network=True, order=45)
   class ChangelogBot(Bot):
       async def setup(self) -> None:
           self.fetcher = self.ctx.fetcher()

       async def handle(self, target: CrawlTarget) -> None:
           result = await self.fetcher.fetch(target.url)
           drafts = read_changelog(result.text)
           async with session_scope() as session:
               rows = await self.ctx.save_records(session, drafts, page_id=None, fallback_url=target.url)
               await frontier.settle(session, target, self.ctx.bot_id, TargetStatus.DONE)
           await self.ctx.announce_records(rows)
           self.ctx.counters.pages += 1

       async def close(self) -> None:
           await self.fetcher.aclose()
   ```

   Leasing, pausing, retries, heartbeats, metrics and logs come from `Bot`. Always use `ctx.fetcher()`: it carries every rule
   about where and how fast.
3. Add the module to `BUILT_IN` in `bots/registry.py`.
4. Give it work. Reuse a kind from `TargetKind`, or invent one and have another bot add rows of it with `new_target(...)`, for example in
   `PageProcessor.follow` in `engine/pages.py`.
5. Let the planner choose it in `planner/assemble.py`, and add name, label and icon in `frontend/src/lib/types.ts`, `labels.ts` and
   `features/bots/bot-icon.tsx`.

### An extractor

- For something new on HTML pages, write a function from `PageDocument` to `list[RecordDraft]` in `extraction/` and call it in
  `extract_content` in `extraction/pipeline.py`. If people should be able to switch it on and off, add a name to `DataType` in `contracts.py`.
- For a new document format, add it to `SUPPORTED_DOCUMENTS` in `extraction/documents.py` with a reader. The Document bot and the link
  sorting pick it up from there.

Extractors do no network or database work, which makes them easy to test with a string of HTML.

### A language model provider

Put a file with one class in `llm/providers/`. Files there are imported automatically. The docstring of `llm/base.py` has a complete
example. Retries, JSON checking, one repair attempt and usage counts are inherited. Anything that speaks the OpenAI
protocol works without code: set `OMNI_LLM_PROVIDER=openai_compatible` and `OMNI_LLM_BASE_URL`.

### An export format

Add a name to `ExportFormat` in `enums.py`, write a `Writer` in `export/writers.py` (`write` gets a batch of rows, `close` finishes the
file), and add it to `FORMATS` there. The API lists it from then on. The dashboard needs the name in `EXPORT_FORMATS` in
`frontend/src/lib/types.ts`.

### A source

Add a `Source` to `sources/finance.py`: how the data may be read (`open`, `api_key`, `feed`, `pages`, `account` or `licensed`), what the
terms say, and presets. A preset is a partial `JobConfig` with a name. `tests/integration/test_api_sources.py` checks every entry.

### A table or column

Change `db/models.py`, then run `alembic revision --autogenerate -m "what changed"` in `backend/` and read the result before you commit it.
`make up` applies it.
