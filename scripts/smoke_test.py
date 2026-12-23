"""Checks a running stack from the outside: sign in, read two public pages of the US Federal Reserve, export the result.

    python scripts/smoke_test.py [http://localhost:8080] [feed address] [page address]

It creates an account and two jobs, so run it against a fresh or disposable setup. Uses OMNI_SMOKE_EMAIL and OMNI_SMOKE_PASSWORD
when an account exists already. Needs nothing but Python.
"""

from __future__ import annotations

import csv
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE, FEED, PAGE = (
    *sys.argv[1:4],
    *(
        "http://localhost:8080",
        "https://www.federalreserve.gov/feeds/press_all.xml",
        "https://www.federalreserve.gov/newsevents/pressreleases.htm",
    )[len(sys.argv[1:4]) :],
)
BASE = BASE.rstrip("/")
LOGIN = {
    "email": os.environ.get("OMNI_SMOKE_EMAIL", "smoke@example.com"),
    "password": os.environ.get("OMNI_SMOKE_PASSWORD", "smoke-test-password"),
}
token = ""


def call(method: str, path: str, body: dict | None = None) -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json"} | ({"Authorization": f"Bearer {token}"} if token else {})
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data, headers, method=method)  # noqa: S310 - address given by the caller
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def api(method: str, path: str, body: dict | None = None) -> dict | list:
    status, data = call(method, f"/api/v1{path}", body)
    if status >= 400:
        raise SystemExit(f"FAILED {method} {path}: {status} {data.decode(errors='replace')[:500]}")
    return json.loads(data) if data else {}


def check(condition: bool, what: str) -> None:
    print(f"{'ok    ' if condition else 'FAILED'} {what}")
    if not condition:
        raise SystemExit(1)


def wait_for(path: str, final: set[str], seconds: int) -> dict:
    deadline = time.monotonic() + seconds
    while True:
        found = api("GET", path)
        assert isinstance(found, dict)
        if found["status"] in final:
            return found
        if time.monotonic() > deadline:
            raise SystemExit(f"FAILED {path} is still {found['status']} after {seconds} seconds")
        time.sleep(1)


def crawl(name: str, instruction: str, config: dict) -> dict:
    job = api("POST", "/jobs", {"name": name, "instruction": instruction, "config": config})
    assert isinstance(job, dict)
    done = wait_for(f"/jobs/{job['id']}", {"completed", "failed", "stopped"}, 240)
    if done["status"] != "completed":
        for line in api("GET", f"/jobs/{job['id']}/logs?limit=30"):
            print("      ", line["level"], line["message"])
    check(
        done["status"] == "completed",
        f"{name}: {done['pages_crawled']} pages, {done['records_extracted']} records {done['error'] or ''}",
    )
    return done


def main() -> None:
    global token
    status, page = call("GET", "/")
    check(status == 200 and b"<div id=" in page, "the dashboard is served")
    status, data = call("GET", "/health")
    check(status == 200, f"health: {data.decode()}")

    if api("GET", "/auth/status")["setup_required"]:
        api("POST", "/auth/register", LOGIN)
    token = api("POST", "/auth/token", LOGIN)["access_token"]
    check(bool(token), "signed in")

    workers = api("GET", "/system")["workers"]
    check(len(workers) > 0, f"{len(workers)} worker(s) reporting")

    feed = crawl(
        "Smoke test, feed",
        "",
        {"start_urls": [FEED], "bot_types": ["api", "validation"], "max_pages": 3, "max_depth": 0},
    )
    check(feed["records_extracted"] >= 5, "the feed gave at least 5 entries")

    rendered = crawl(
        "Smoke test, browser",
        "Collect the links",
        {"start_urls": [PAGE], "max_pages": 1, "max_depth": 0, "render": "always", "use_sitemap": False},
    )
    pages = api("GET", f"/jobs/{rendered['id']}/pages?limit=5")["items"]
    check(bool(pages) and pages[0]["method"] == "browser", "Chromium opened a page")

    export = api("POST", "/exports", {"job_id": feed["id"], "format": "csv"})
    assert isinstance(export, dict)
    listed = {}
    deadline = time.monotonic() + 60
    while listed.get("status") not in ("completed", "failed") and time.monotonic() < deadline:
        time.sleep(1)
        listed = next(
            item
            for item in api("GET", f"/exports?job_id={feed['id']}")["items"]
            if item["id"] == export["id"]
        )
    check(listed.get("status") == "completed", f"the export finished {listed.get('error') or ''}")
    status, data = call("GET", f"/api/v1/exports/{export['id']}/download")
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
    check(status == 200 and len(rows) > 5, f"the CSV has {len(rows) - 1} rows")
    print("The whole stack works.")


if __name__ == "__main__":
    main()
