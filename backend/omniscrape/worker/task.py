"""Entry point of a task process: `python -m omniscrape.worker.task prepare|export <id>`."""

from __future__ import annotations

import asyncio
import sys
import uuid

from omniscrape.db.session import dispose_engine, get_engine
from omniscrape.logging import configure_logging
from omniscrape.orchestration.redis import close_redis


async def main(kind: str, entity_id: uuid.UUID) -> None:
    get_engine(pool_size=3, max_overflow=5)
    try:
        if kind == "prepare":
            from omniscrape.orchestration.prepare import prepare

            await prepare(entity_id)
        elif kind == "export":
            from omniscrape.export.runner import run_export

            await run_export(entity_id)
        else:
            raise SystemExit(f"Unknown task: {kind}")
    finally:
        await close_redis()
        await dispose_engine()


if __name__ == "__main__":
    configure_logging("task")
    asyncio.run(main(sys.argv[1], uuid.UUID(sys.argv[2])))
