from __future__ import annotations

import asyncio
import json
import uuid

from starlette.datastructures import Headers

from omniscrape.api import live
from omniscrape.api.columns import label_for
from omniscrape.api.live import Client, LiveHub, Outbox
from omniscrape.api.origins import origin_allowed
from omniscrape.api.throttle import _network
from omniscrape.orchestration.events import channel_for


async def drain(outbox: Outbox) -> list[str]:
    return [await outbox.get() for _ in range(len(outbox))]


async def test_outbox_drops_the_oldest_stream_events_and_keeps_state(monkeypatch):
    monkeypatch.setattr(live, "STREAM_LIMIT", 3)
    outbox = Outbox()
    outbox.put("job.updated", "job", "job 1")
    for n in range(5):
        outbox.put("log", f"line {n}", f"log {n}")
    outbox.put("bot.updated", "bot", "bot 1")
    outbox.put("job.updated", "job", "job 2")
    assert outbox.dropped == 2
    assert await drain(outbox) == ["log 2", "log 3", "log 4", "bot 1", "job 2"]
    outbox.put("log", "again", "log 9")
    assert await drain(outbox) == ["log 9"]


async def test_outbox_bounds_state_too(monkeypatch):
    monkeypatch.setattr(live, "STATE_LIMIT", 2)
    outbox = Outbox()
    outbox.put("log", None, "log")
    for n in range(4):
        outbox.put("bot.updated", str(n), str(n))
    assert await drain(outbox) == ["log", "2", "3"]


async def test_outbox_waits():
    outbox = Outbox()
    waiting = asyncio.create_task(outbox.get())
    await asyncio.sleep(0)
    assert not waiting.done()
    outbox.put("log", None, "x")
    assert await asyncio.wait_for(waiting, 1) == "x"


async def test_delivery():
    hub, user, job = LiveHub(), uuid.uuid4(), uuid.uuid4()
    quiet, one, everything = Client(user), Client(user), Client(user)
    one.subscribe(job)
    everything.subscribe(None)
    hub._clients[channel_for(user)] = {quiet, one, everything}

    def send(type: str, job_id: uuid.UUID) -> None:
        hub._deliver(
            channel_for(user),
            json.dumps({"type": type, "job_id": str(job_id), "data": {"id": uuid.uuid4().hex}}).encode(),
        )

    send("log", job)
    send("record.created", uuid.uuid4())
    send("bot.updated", job)
    for broken in (b"nonsense", b"[]", b"{}", b"null", b"\xff{"):
        hub._deliver(channel_for(user), broken)
    assert [len(client.outbox) for client in (quiet, one, everything)] == [1, 2, 3]


def test_origins():
    def allowed(origin: str | None, host: str = "scrape.example:8080") -> bool:
        return origin_allowed(Headers({"host": host} | ({"origin": origin} if origin is not None else {})))

    assert allowed("http://localhost:5173") and allowed("HTTP://LOCALHOST:5173")
    assert allowed("http://scrape.example:8080") and allowed("https://scrape.example:8080")
    for origin in (
        None,
        "",
        "null",
        "http://scrape.example",
        "http://scrape.example:80801",
        "ftp://scrape.example:8080",
        "http://x@scrape.example:8080",
        "scrape.example:8080",
    ):
        assert not allowed(origin), origin
    assert not allowed("http://", host="")


def test_addresses_are_grouped_by_household():
    assert _network("203.0.113.9") == "203.0.113.9" == _network("::ffff:203.0.113.9")
    assert _network("2001:db8:1:2:3:4:5:6") == _network("2001:db8:1:2::9") != _network("2001:db8:1:3::9")
    assert _network("testclient") == "testclient"


def test_labels():
    assert [label_for(key) for key in ("posted_date", "Job-Title", "url", "_")] == [
        "Posted date",
        "Job Title",
        "URL",
        "_",
    ]
