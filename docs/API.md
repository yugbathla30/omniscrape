# REST and WebSocket API

Base path `/api/v1`. JSON in and out. Shapes are the models in `backend/omniscrape/schemas.py` (named in brackets) and `contracts.py`.
Interactive docs: `/api/docs`.

**Auth.** Sign in sets an HttpOnly, SameSite=Lax cookie `omni_session`. API clients send `Authorization: Bearer <token>` from
`POST /auth/token`. Cookie-authenticated writes must come from an allowed `Origin`. Every resource is scoped to its owner; another
user's id returns 404.

**Errors.** `{"detail": "Readable sentence"}`; validation errors are 422 with FastAPI's list. 401 not signed in, 403 not allowed,
404 missing, 409 not possible in the current state, 429 too many sign-in attempts.

**Lists** return `{items, total}` and take `limit` (default 50, max 500) and `offset`.

| Method and path | Body or query | Returns |
|---|---|---|
| GET `/auth/status` | | [AuthStatus] public |
| POST `/auth/register` | [RegisterIn] | [UserOut] 201, signs in. The first account becomes admin; later ones need `OMNI_ALLOW_REGISTRATION` |
| POST `/auth/login` | [LoginIn] | [UserOut], sets the cookie |
| POST `/auth/token` | [LoginIn] | [TokenOut] |
| POST `/auth/logout` | | 204 |
| GET `/overview` | `range=24h\|7d\|30d` | see below |
| GET POST `/projects`, PATCH DELETE `/projects/{id}` | [ProjectIn] | [ProjectOut]; delete cascades and is 409 while a job is active |
| GET POST `/schemas`, PUT DELETE `/schemas/{id}` | [SchemaIn] | [SchemaOut] |
| GET POST `/credentials`, DELETE `/credentials/{id}` | [CredentialIn] | [CredentialOut], never the secret |
| POST `/inspect` | [InspectIn] | [InspectOut]. Reads the site and proposes a plan; nothing is stored. Up to about 30 s |
| GET `/sources` | | `{reviewed, items}`: the finance source catalog, each with its presets, what it needs and the user's last check |
| POST `/sources/check` | `{url, identity?}` | `{url, source_id, verdict, reason, suggestion, status_code, title, traits, crawl_delay, checked_at}`. `verdict` is one of `open`, `needs_browser`, `robots`, `bot_check`, `sign_in`, `paywall`, `refused`, `rate_limited`, `not_found`, `unreachable`, `failed`. For the start address of a preset the data itself is read: `records` (on the first page), `more` and `sample`. Call it once per address |
| POST `/jobs` | [JobCreate] | [JobOut] 201 |
| GET `/jobs` | `status` (repeatable), `project_id`, `search`, `limit`, `offset` | list of [JobOut], each with `queue` and `record_counts` |
| GET DELETE `/jobs/{id}` | | [JobOut]; delete is 409 while active |
| POST `/jobs/{id}/pause` `/resume` `/stop` | | [JobOut] |
| POST `/jobs/{id}/rerun` | | new [JobOut] 201 with the same settings |
| GET `/jobs/{id}/bots` | | array of [BotOut] |
| GET `/jobs/{id}/logs` | `after_seq`, `before_seq`, `level` (repeatable), `bot_id`, `search`, `limit` | array of [LogOut], ascending by seq; without `after_seq`, the latest ones |
| GET `/jobs/{id}/sites` | | one [SiteOut] for each site of the job: pages read, records, closed, failed, and the main reason |
| GET `/jobs/{id}/pages` | `search`, `change_status`, `limit`, `offset` | list of [PageOut] |
| GET `/jobs/{id}/targets` | `status`, `kind`, `limit`, `offset` | list of [TargetOut] |
| GET `/jobs/{id}/failures` | | array of `{error_class, count, reason, suggestion, sample_urls}` |
| GET `/jobs/{id}/profiles` | | list of [SiteProfile], one for each site that was inspected |
| GET `/jobs/{id}/metrics` | | array of `{sampled_at, pages, records, errors, memory_mb, cpu_percent}` summed over the job's bots, up to 200 points |
| GET `/bots` | `active=true`, `status`, `bot_type`, `job_id`, `limit`, `offset` | list of [BotOut] |
| GET PATCH `/bots/{id}` | [BotPatch] | [BotOut] |
| GET `/bots/{id}/metrics` | | array of [MetricOut], latest 200 ascending |
| POST `/bots/{id}/pause` `/resume` `/stop` | | [BotOut] |
| GET `/bot-types` | | array of [BotTypeInfo] |
| GET `/records` | `job_id`, `record_type`, `status` (repeatable), `bot_id`, `method`, `search`, `filters` (JSON array of [FieldFilter]), `sort` (data key or `created_at`, `confidence`, `source_url`), `order=asc\|desc`, `limit`, `offset` | [RecordPage] |
| GET `/records/facets` | `job_id` | [RecordFacets] |
| GET DELETE `/records/{id}` | | [RecordDetail] |
| GET `/export-formats` | | array of `{format, label, extension, available, note}` |
| POST `/exports` | [ExportIn] | [ExportOut] 201 |
| GET `/exports` | `job_id`, `limit`, `offset` | list of [ExportOut] |
| GET `/exports/{id}/download` | | the file |
| DELETE `/exports/{id}` | | 204 |
| GET `/system` | | `{version, environment, native_core, workers: [WorkerOut], queues: {name: length}, llm: {enabled, provider, model, base_url_host}, limits: {max_pages_per_job, max_depth, min_crawl_delay_seconds, max_domain_concurrency}, user_agent}` |
| POST `/system/llm-test` | | `{ok, latency_ms, error}` admin only |
| GET `/audit-logs` | `action`, `limit`, `offset` | list of [AuditOut]; members see their own, admins see all |
| GET `/health` (no prefix) | | `{status, database, redis}` public, 503 when either is down |

**Overview**

```json
{"range": "24h",
 "totals": {"jobs": 12, "active_jobs": 1, "active_bots": 4, "pages_crawled": 900, "records_extracted": 4100, "failed_requests": 7, "queue_length": 32, "pages_per_minute": 41.5, "success_rate": 0.992},
 "activity": [{"bucket": "2026-12-22T10:00:00Z", "pages": 80, "records": 300, "failures": 1}],
 "records_by_type": [{"record_type": "job_opening", "count": 1200}],
 "failures_by_class": [{"error_class": "timeout", "count": 4, "suggestion": "..."}],
 "recent_jobs": [JobOut], "workers": [WorkerOut]}
```

`activity` always has every bucket in the range (hourly for 24h, 6-hourly for 7d, daily for 30d), zeros included.
`pages_per_minute` is pages over bot running time for jobs in the range.

## WebSocket `/api/v1/ws`

Authenticates with the session cookie, or with a first message `{"type":"auth","token":"..."}` within 5 seconds. The `Origin` must be
allowed. After `{"type":"ready"}` the client may send `{"type":"subscribe","job_id":"<uuid>"}` to get one job's `log` and
`record.created` events, or `{"type":"subscribe","job_id":null}` to get them for every job. Until it subscribes it only gets `job.updated`,
`bot.updated` and `export.updated`. The server sends `{"type":"ping"}` every 20 s.

Events are `{"type", "job_id", "data"}`:

| type | data |
|---|---|
| `job.updated` | [JobOut] with `queue` and `record_counts` |
| `bot.updated` | [BotOut], about once a second while a bot runs |
| `log` | [LogOut] |
| `record.created` | [RecordOut], sampled when a bot saves many at once |
| `export.updated` | [ExportOut] |
