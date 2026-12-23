"""Fails when .env.example and the settings in the code disagree. Run by `make lint` and in CI."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from omniscrape.config import Settings  # noqa: E402

# Read by docker-compose.yml, not by the application.
COMPOSE_ONLY = {
    "OMNI_HTTP_PORT",
    "OMNI_VERSION",
    "OMNI_WORKERS",
    "OMNI_POSTGRES_CONNECTIONS",
    "OMNI_WORKER_MEMORY",
    "OMNI_API_MEMORY",
    "OMNI_POSTGRES_MEMORY",
    "OMNI_WORKER_STOP_GRACE",
}


def main() -> int:
    documented = set(re.findall(r"^#?(OMNI_[A-Z0-9_]+)=", (ROOT / ".env.example").read_text(), re.M))
    known = {f"OMNI_{name.upper()}" for name in Settings.model_fields} | COMPOSE_ONLY
    for name in sorted(known - documented):
        print(f".env.example does not explain {name}", file=sys.stderr)
    for name in sorted(documented - known):
        print(f".env.example has {name}, which nothing reads", file=sys.stderr)
    return 1 if known != documented else 0


if __name__ == "__main__":
    sys.exit(main())
