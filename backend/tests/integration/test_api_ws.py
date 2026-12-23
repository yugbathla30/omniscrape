"""The WebSocket, over a real server and a real client, because timing and closing are what matters here."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from typing import Any

import pytest
import uvicorn
from sqlalchemy import update
from test_api_support import (
    MISSING,
    ORIGIN,
    Account,
    add_job,
    anna_fixture,  # noqa: F401
    app_fixture,  # noqa: F401
    ben_fixture,  # noqa: F401
)
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from omniscrape.api import live
from omniscrape.api.deps import SESSION_COOKIE
from omniscrape.api.routes import ws
from omniscrape.db.models import User
from omniscrape.orchestration.events import publish
from omniscrape.security.tokens import issue_token

pytestmark = pytest.mark.integration


@pytest.fixture
async def address(app: Any) -> AsyncIterator[str]:
    listener = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    while not server.started:
        await asyncio.sleep(0.01)
    yield f"ws://127.0.0.1:{listener.getsockname()[1]}/api/v1/ws"
    server.should_exit = True
    await task


def as_browser(address: str, account: Account, origin: str | None = ORIGIN) -> connect:
    return connect(
        address,
        origin=origin,
        additional_headers={"Cookie": f"{SESSION_COOKIE}={issue_token(account.user)[0]}"},
        proxy=None,
    )  # type: ignore[arg-type]


async def receive(client: ClientConnection, seconds: float = 3) -> dict[str, Any]:
    return json.loads(await asyncio.wait_for(client.recv(), seconds))


async def silent(client: ClientConnection) -> bool:
    try:
        await receive(client, 0.2)
    except TimeoutError:
        return True
    return False


async def closed(client: ClientConnection, seconds: float = 3) -> tuple[int, str]:
    with pytest.raises(ConnectionClosed) as caught:
        while True:
            await receive(client, seconds)
    assert caught.value.rcvd is not None
    return caught.value.rcvd.code, caught.value.rcvd.reason


async def test_cookie_session_gets_its_own_events_only(address, db, redis, anna: Account, ben: Account):
    async with as_browser(address, anna) as client, as_browser(address, ben) as other:
        assert await receive(client) == {"type": "ready"} == await receive(other)
        await publish(redis, anna.user.id, "job.updated", MISSING, {"id": MISSING, "status": "running"})
        assert await receive(client) == {
            "type": "job.updated",
            "job_id": MISSING,
            "data": {"id": MISSING, "status": "running"},
        }
        assert await silent(other)


async def test_logs_need_a_subscription(address, db, redis, anna: Account, ben: Account):
    job, second, theirs = (
        await add_job(db, anna.user),
        await add_job(db, anna.user),
        await add_job(db, ben.user),
    )

    async def log(which: Any) -> None:
        await publish(redis, anna.user.id, "log", which.id, {"id": "l1", "message": which.name})

    async with as_browser(address, anna) as client:
        assert (await receive(client))["type"] == "ready"
        await log(job)
        assert await silent(client)
        for refused in (str(theirs.id), MISSING):
            await client.send(json.dumps({"type": "subscribe", "job_id": refused}))
            assert await receive(client) == {"type": "error", "detail": "Job not found."}
        for nonsense in ("hello", "{}", '{"type": "subscribe"}', '{"type": "subscribe", "job_id": 5}'):
            await client.send(nonsense)
            assert (await receive(client))["type"] == "error"
        await client.send(json.dumps({"type": "subscribe", "job_id": str(job.id)}))
        assert await receive(client) == {"type": "subscribed", "job_id": str(job.id)}
        await log(second)
        await log(job)
        assert (await receive(client))["job_id"] == str(job.id)
        await client.send(json.dumps({"type": "subscribe", "job_id": None}))
        assert await receive(client) == {"type": "subscribed", "job_id": None}
        await log(second)
        assert (await receive(client))["job_id"] == str(second.id)


async def test_token_in_the_first_message(address, anna: Account, monkeypatch):
    token = issue_token(anna.user)[0]
    async with connect(address, proxy=None) as client:
        await client.send(json.dumps({"type": "auth", "token": token}))
        assert await receive(client) == {"type": "ready"}
    for message in (
        json.dumps({"type": "auth", "token": "forged"}),
        json.dumps({"type": "subscribe", "job_id": None}),
        "x" * 5000,
    ):
        async with connect(address, proxy=None) as client:
            await client.send(message)
            code, _ = await closed(client)
            assert code == (1009 if len(message) > 4096 else 1008)
    monkeypatch.setattr(ws, "AUTH_SECONDS", 0.1)
    async with connect(address, proxy=None) as client:
        assert await closed(client) == (1008, "Sign in within 5 seconds")


async def test_other_sites_are_refused(address, anna: Account):
    for origin in ("https://evil.example", "null"):
        with pytest.raises(InvalidStatus) as refused:
            async with as_browser(address, anna, origin):
                pass
        assert refused.value.response.status_code == 403
    async with as_browser(
        address, anna, address.replace("ws:", "http:").removesuffix("/api/v1/ws")
    ) as client:  # our own page
        assert await receive(client) == {"type": "ready"}


async def test_a_cookie_without_an_origin_is_not_enough(address, anna: Account, monkeypatch):
    monkeypatch.setattr(ws, "AUTH_SECONDS", 0.2)
    async with as_browser(address, anna, None) as client:
        assert (await closed(client))[0] == 1008


async def test_ping_and_the_end_of_a_session(address, db, anna: Account, monkeypatch):
    monkeypatch.setattr(ws, "PING_SECONDS", 0.1)
    async with as_browser(address, anna) as client:
        assert [await receive(client), await receive(client)] == [{"type": "ready"}, {"type": "ping"}]
        await db.execute(update(User).where(User.id == anna.user.id).values(token_version=5))
        await db.commit()
        assert await closed(client) == (1008, "The session has ended. Sign in again")


async def test_leaving_unsubscribes_and_shutdown_closes(app, address, redis, anna: Account):
    hub: live.LiveHub = app.state.live
    async with as_browser(address, anna) as first, as_browser(address, anna) as second:
        await receive(first), await receive(second)
        assert await redis.pubsub_numsub(live.channel_for(anna.user.id)) == [
            (live.channel_for(anna.user.id).encode(), 1)
        ]  # shared
        await first.close()
        await publish(redis, anna.user.id, "job.updated", MISSING, {"id": MISSING})
        assert (await receive(second))["type"] == "job.updated"
    for _ in range(50):
        if not hub._clients:
            break
        await asyncio.sleep(0.02)
    assert await redis.pubsub_numsub(live.channel_for(anna.user.id)) == [
        (live.channel_for(anna.user.id).encode(), 0)
    ]
    async with as_browser(address, anna) as client:
        await receive(client)
        await hub.close()
        assert (await closed(client))[0] == 1012
    async with as_browser(address, anna) as client:  # and it starts again when someone connects
        assert await receive(client) == {"type": "ready"}


async def test_a_lost_redis_connection_makes_clients_reconnect(app, address, redis, anna: Account):
    await app.state.live.close()  # so that the next visitor starts a new subscriber
    others = {entry["id"] for entry in await redis.client_list(_type="pubsub")}
    async with as_browser(address, anna) as client:
        await receive(client)
        # Only this app's own subscriber: the Redis server may be shared. Its address is no help, because Docker changes it on the way.
        [own] = {entry["id"] for entry in await redis.client_list(_type="pubsub")} - others
        assert await redis.client_kill_filter(_id=own) == 1
        code, reason = await closed(client)
        assert code == 1012 and "Reconnect and reload" in reason
    async with as_browser(address, anna) as client:
        assert await receive(client) == {"type": "ready"}


async def test_too_many_connections(address, anna: Account, monkeypatch):
    monkeypatch.setattr(live, "CLIENTS_PER_USER", 1)
    async with as_browser(address, anna) as first:
        await receive(first)
        async with as_browser(address, anna) as second:
            assert (await closed(second))[0] == 1013


async def test_a_burst_does_not_block_others(address, redis, anna: Account, ben: Account):
    """One client reads nothing while thousands of large events arrive for it."""
    async with as_browser(address, anna) as slow, as_browser(address, ben) as quick:
        await receive(slow), await receive(quick)
        await slow.send('{"type": "subscribe", "job_id": null}')
        assert (await receive(slow))["type"] == "subscribed"
        for start in range(0, 6000, 500):
            await asyncio.gather(
                *(
                    publish(redis, anna.user.id, "log", MISSING, {"id": str(n), "n": n, "text": "x" * 4000})
                    for n in range(start, start + 500)
                )
            )
        await publish(redis, anna.user.id, "log", MISSING, {"id": "last", "n": 6000})
        await publish(redis, ben.user.id, "job.updated", MISSING, {"id": MISSING})
        assert (await receive(quick))["type"] == "job.updated"
        numbers = []
        while not numbers or numbers[-1] != 6000:
            numbers.append((await receive(slow))["data"]["n"])
        assert len(numbers) < 6000  # the oldest were dropped, and the newest arrived
