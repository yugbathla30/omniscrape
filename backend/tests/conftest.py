"""Shared fixtures. Unit tests need nothing. Integration tests need PostgreSQL and Redis:

OMNI_TEST_DATABASE_URL  default postgresql+psycopg://omniscrape:omniscrape@localhost:5432/omni_test (created when missing)
OMNI_TEST_REDIS_URL     default redis://localhost:6379/15
"""

from __future__ import annotations

import os
import tempfile

TEST_DATABASE_URL = os.environ.get(
    "OMNI_TEST_DATABASE_URL", "postgresql+psycopg://omniscrape:omniscrape@localhost:5432/omni_test"
)
TEST_REDIS_URL = os.environ.get("OMNI_TEST_REDIS_URL", "redis://localhost:6379/15")

# Settings are read once per process, so this has to happen before anything imports them.
os.environ.update(
    {
        "OMNI_ENVIRONMENT": "test",
        "OMNI_DATABASE_URL": TEST_DATABASE_URL,
        "OMNI_REDIS_URL": TEST_REDIS_URL,
        "OMNI_SECRET_KEY": "test-only-secret-key-that-is-long-enough-000",
        "OMNI_STORAGE_DIR": os.environ.get("OMNI_TEST_STORAGE_DIR") or tempfile.mkdtemp(prefix="omni-test-"),
        # 127.0.1.1 to 127.0.1.12 stand for a dozen different sites.
        "OMNI_SSRF_ALLOW_HOSTS": ",".join(
            ["127.0.0.1", "localhost", *(f"127.0.1.{n}" for n in range(1, 13))]
        ),
        "OMNI_MIN_CRAWL_DELAY_SECONDS": "0",
        "OMNI_LLM_PROVIDER": "none",
        "OMNI_EXPORT_POSTGRES_URL": "",
        "OMNI_ALLOW_REGISTRATION": "true",
        "OMNI_LOG_LEVEL": "WARNING",
    }
)

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402


@pytest.fixture(scope="session")
def site():
    """Base URL of the local test website."""
    from testsite.server import running_site

    with running_site() as url:
        yield url


@pytest.fixture(scope="session")
def database():
    """Create the test database and an empty schema once per run."""
    import psycopg
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    from omniscrape.db import models  # noqa: F401
    from omniscrape.db.base import Base

    url = make_url(TEST_DATABASE_URL)
    admin = f"postgresql://{url.username}:{url.password}@{url.host}:{url.port or 5432}/postgres"
    try:
        with psycopg.connect(admin, autocommit=True, connect_timeout=3) as conn:
            if not conn.execute("select 1 from pg_database where datname = %s", (url.database,)).fetchone():
                conn.execute(f'create database "{url.database}"')
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL is not available: {exc}")
    engine = create_engine(TEST_DATABASE_URL)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    engine.dispose()
    return TEST_DATABASE_URL


@pytest_asyncio.fixture
async def db(database):
    """A session on a clean database. Every table is emptied first."""
    from sqlalchemy import text

    from omniscrape.db.base import Base
    from omniscrape.db.session import session_factory

    async with session_factory()() as session:
        tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
        await session.execute(text(f"truncate {tables} restart identity cascade"))
        await session.commit()
        yield session


@pytest_asyncio.fixture
async def redis():
    from redis.asyncio import Redis

    client = Redis.from_url(TEST_REDIS_URL)
    try:
        await client.ping()
    except Exception as exc:
        pytest.skip(f"Redis is not available: {exc}")
    await client.flushdb()
    yield client
    await client.aclose()
