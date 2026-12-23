#!/usr/bin/env bash
# Writes what the running Docker setup has crawled to report/: every job and site, a sample of the records, what went wrong, and a few
# stored pages per site, which show why a value was read the way it was.
# Run it with: bash scripts/report.sh [records for each site, 30]. Meant for showing somebody how a crawl went. Accounts, passwords, API keys and the SEC identity are not in it.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
per_site="${1:-30}"
[[ "$per_site" =~ ^[0-9]+$ ]] || { echo "Give a number of records for each site, such as: bash scripts/report.sh 200" >&2; exit 2; }

ask() { docker compose exec -T postgres psql --username=omniscrape --dbname=omniscrape --no-psqlrc --quiet --set=ON_ERROR_STOP=1 "$@"; }

jobs="$(ask -At -c "select count(*) from scraping_jobs")"
if [ "$jobs" = 0 ]; then
    echo "There are no crawls yet. Checks on the Sources page aren't stored. To save those instead, run:"
    echo "  mkdir -p report && make check > report/check.txt"
    exit 1
fi
mkdir -p report
echo '*' > report/.gitignore

ask -At -c "
select json_build_object('id', j.id, 'name', j.name, 'start_urls', j.config->'start_urls', 'instruction', j.instruction, 'status', j.status,
    'error_class', j.error_class, 'error', j.error, 'pages', j.pages_crawled, 'records', j.records_extracted, 'failed', j.failed_requests,
    'fields', j.plan->'extraction_schema', 'bots', j.plan->'bot_types', 'settings', j.config - 'start_urls' - 'identity' - 'credential_id' - 'extraction_schema',
    'seconds', round(extract(epoch from coalesce(j.finished_at, now()) - j.started_at)), 'created', j.created_at,
    'addresses', (select json_object_agg(status, n) from (select status, count(*) n from crawl_targets t where t.job_id = j.id group by status) s))
from scraping_jobs j order by j.created_at" > report/jobs.jsonl

ask -At -c "
select json_build_object('job', j.name, 'type', r.record_type, 'status', r.status, 'method', r.method, 'confidence', round(r.confidence::numeric, 2),
    'from', r.source_url, 'issues', r.issues, 'data', (select json_object_agg(key, case when length(value::text) > 500 then to_jsonb(left(value::text, 500) || '…') else value end)
    from jsonb_each(r.data)))
from scraping_jobs j join (select *, row_number() over (partition by job_id, substring(source_url from '://([^/:]+)') order by md5(id::text)) as place
    from extracted_records) r on r.job_id = j.id and r.place <= $per_site
order by j.created_at, r.source_url, r.place" > report/records.jsonl

ask -At -c "
select json_build_object('job', j.name, 'status', t.status, 'why', t.error_class, 'message', t.error, 'addresses', count(*), 'for_example', min(t.url))
from crawl_targets t join scraping_jobs j on j.id = t.job_id
where t.error is not null group by j.id, j.name, j.created_at, t.status, t.error_class, t.error order by j.created_at, count(*) desc" > report/problems.jsonl

ask -At -c "
select json_build_object('job', j.name, 'at', l.created_at, 'level', l.level, 'event', l.event, 'message', l.message)
from scraping_jobs j cross join lateral (select * from job_logs l where l.job_id = j.id
    and (l.level in ('warning', 'error') or l.event in ('site.profiled', 'site.sitemap', 'job.planned')) order by l.seq limit 60) l
order by j.created_at, l.seq" > report/log.jsonl

ask --pset=border=1 --pset=footer=off -c "
select left(j.name, 34) as job, left(j.config->'start_urls'->>0, 58) as address, j.status, j.pages_crawled as pages, j.records_extracted as records,
    left(coalesce(j.error, ''), 70) as problem
from scraping_jobs j order by j.created_at" | tee report/summary.txt

ask --pset=border=1 --pset=footer=off -c "
select left(j.name, 30) as job, t.domain as site, count(*) filter (where t.metered and t.status = 'done') as read,
    (select count(*) from extracted_records r join crawled_pages p on p.id = r.page_id join crawl_targets o on o.job_id = j.id and o.url_hash = p.url_hash and o.metered
        where r.job_id = j.id and o.domain = t.domain and r.status <> 'duplicate') as records,
    count(*) filter (where t.status = 'blocked') as closed, count(*) filter (where t.status = 'failed') as failed, count(*) filter (where t.status = 'skipped') as skipped,
    left(coalesce(max(t.error) filter (where t.status in ('blocked', 'failed')), max(t.error) filter (where t.error_class is not null), ''), 60) as why
from scraping_jobs j join crawl_targets t on t.job_id = j.id group by j.id, j.name, j.created_at, t.domain order by j.created_at, read desc" > report/sites.txt

# Up to three pages for each site, the ones with most records first.
ask -At -F ' ' -c "
select blob_key, site from (select p.blob_key, t.domain as site, row_number() over (partition by t.domain order by count(r.id) desc) as place
    from crawled_pages p join crawl_targets t on t.job_id = p.job_id and t.url_hash = p.url_hash and t.metered left join extracted_records r on r.page_id = p.id
    where p.blob_key like '%.html.gz' group by p.id, p.blob_key, t.domain) s where place <= 3" > report/pages.txt
if [ -s report/pages.txt ]; then
    cut -d' ' -f1 report/pages.txt | sort -u | docker compose exec -T api tar -C /data/storage -cf - -T - > report/pages.tar || rm -f report/pages.tar
fi

echo
echo "$jobs crawls saved to $(pwd)/report"
