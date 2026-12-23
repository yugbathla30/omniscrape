"""Container health check: python healthcheck.py api|worker|scheduler

Exits with 0 when the service in this container works. It does not import the application, because it runs every few seconds.
"""

from __future__ import annotations

import os
import sys
import urllib.request

WORKER_MAX_AGE_SECONDS = 30


def http(url: str) -> str | None:
    with urllib.request.urlopen(url, timeout=4) as response:  # noqa: S310 - fixed loopback addresses
        return None if response.status == 200 else f"{url} answered {response.status}"


def worker() -> str | None:
    """The worker reports to the database every two seconds. A report that is missing or old means it hangs."""
    import psycopg

    url = os.environ["OMNI_DATABASE_URL"].replace("+psycopg", "", 1)
    with psycopg.connect(url, connect_timeout=3) as connection:
        age = connection.execute(
            "select extract(epoch from now() - max(heartbeat_at)) from workers where hostname = %s",
            (os.uname().nodename,),
        ).fetchone()[0]
    if age is None:
        return "this worker has not reported yet"
    return None if age < WORKER_MAX_AGE_SECONDS else f"the last report is {age:.0f} seconds old"


def scheduler() -> str | None:
    """One scheduler holds the leader key at a time and renews it every round. Copies on standby are healthy too."""
    from redis import Redis

    with Redis.from_url(os.environ["OMNI_REDIS_URL"], socket_timeout=3) as client:
        return None if client.exists("omni:scheduler:leader") else "no scheduler is leading"


CHECKS = {
    "api": lambda: http("http://127.0.0.1:8000/health"),
    "worker": worker,
    "scheduler": scheduler,
}


def main() -> int:
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    if name not in CHECKS:
        print(f"usage: healthcheck.py {'|'.join(CHECKS)}", file=sys.stderr)
        return 2
    try:
        problem = CHECKS[name]()
    except Exception as exc:
        problem = f"{type(exc).__name__}: {exc}"
    if problem:
        print(problem, file=sys.stderr)
    return 1 if problem else 0


if __name__ == "__main__":
    sys.exit(main())
