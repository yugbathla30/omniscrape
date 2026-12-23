from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit

import structlog
from fastapi import APIRouter

from omniscrape import __version__
from omniscrape.api.deps import AdminUser, CurrentUser, SessionDep
from omniscrape.api.workers import list_workers
from omniscrape.config import get_settings
from omniscrape.errors import OmniError
from omniscrape.orchestration.broker import BOT_QUEUES, TASK_QUEUES, broker
from omniscrape.orchestration.redis import get_redis

router = APIRouter(prefix="/system", tags=["system"])
log = structlog.get_logger()

PROBE = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}


async def _queue_lengths() -> dict[str, int]:
    """Messages waiting for a worker. Dramatiq keeps delayed ones in a second list per queue, <name>.DQ."""
    names = (*BOT_QUEUES, *TASK_QUEUES)
    async with get_redis().pipeline(transaction=False) as pipe:
        for name in names:
            pipe.llen(f"{broker.namespace}:{name}")
            pipe.llen(f"{broker.namespace}:{name}.DQ")
        lengths = await pipe.execute()
    return {name: lengths[2 * position] + lengths[2 * position + 1] for position, name in enumerate(names)}


@router.get("")
async def system(user: CurrentUser, session: SessionDep) -> dict[str, Any]:
    from omniscrape.net import urls

    settings = get_settings()
    enabled = settings.llm_enabled
    return {
        "version": __version__,
        "environment": settings.environment,
        "native_core": bool(urls.NATIVE),
        "workers": await list_workers(session),
        "queues": await _queue_lengths(),
        "llm": {
            "enabled": enabled,
            "provider": settings.llm_provider if enabled else None,
            "model": settings.llm_model if enabled else None,
            # Only the host: the rest of the address can hold a key.
            "base_url_host": urlsplit(settings.llm_base_url).hostname
            if enabled and settings.llm_base_url
            else None,
        },
        "limits": {
            "max_pages_per_job": settings.max_pages_per_job,
            "max_depth": settings.max_depth,
            "min_crawl_delay_seconds": settings.min_crawl_delay_seconds,
            "max_domain_concurrency": settings.max_domain_concurrency,
        },
        "user_agent": settings.user_agent,
    }


@router.post("/llm-test")
async def test_llm(user: AdminUser, session: SessionDep) -> dict[str, Any]:
    """Send the configured model one tiny request."""
    from omniscrape.llm.base import get_provider

    await session.commit()  # give the connection back; a model can take a minute to answer
    provider = get_provider(get_settings())
    if provider is None:
        return {
            "ok": False,
            "latency_ms": None,
            "error": "No model is set. Set OMNI_LLM_PROVIDER and OMNI_LLM_MODEL, then restart.",
        }
    started = time.perf_counter()
    try:
        await provider.complete_json(
            system="Reply with JSON only.", prompt='Set "answer" to "ready".', schema=PROBE
        )
        error = None
    except OmniError as exc:
        error = exc.message
    except Exception as exc:
        log.exception("model test failed")
        error = f"The model call failed ({type(exc).__name__}). The server log has the details."
    finally:
        await provider.aclose()
    return {"ok": error is None, "latency_ms": round((time.perf_counter() - started) * 1000), "error": error}
