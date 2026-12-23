"""Live events for browsers. One Redis subscriber per process feeds every connected client.

A slow client never holds up the others: each has its own bounded outbox. State updates (job, bot, export) replace the older
update of the same thing; log lines and records beyond the limit push out the oldest ones.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections import OrderedDict, defaultdict, deque
from typing import Any

import orjson
import structlog
from redis.asyncio.client import PubSub
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from omniscrape.orchestration.events import channel_for
from omniscrape.orchestration.redis import get_redis

log = structlog.get_logger()

STREAM_EVENTS = frozenset({"log", "record.created"})
STREAM_LIMIT = 500
STATE_LIMIT = 2000
CLIENTS_PER_USER = 20
KEEPALIVE_CHANNEL = "omni:events"  # keeps the subscriber connected while nobody is online


class TooManyClients(Exception):
    pass


class Outbox:
    """What one client still has to receive, in order."""

    def __init__(self) -> None:
        self._items: OrderedDict[object, str] = OrderedDict()
        self._streamed: deque[object] = deque()
        self._ready = asyncio.Event()
        self.dropped = 0

    def __len__(self) -> int:
        return len(self._items)

    def put(self, type: str, subject: str | None, payload: str) -> None:
        if type in STREAM_EVENTS or subject is None:
            key: object = object()
            self._streamed.append(key)
            if len(self._streamed) > STREAM_LIMIT:
                self._items.pop(self._streamed.popleft(), None)
                self.dropped += 1
        else:
            key = (type, subject)
            self._items.pop(key, None)  # goes to the back, so a client never sees time run backwards
            if len(self._items) - len(self._streamed) >= STATE_LIMIT:
                self._items.pop(next(k for k in self._items if isinstance(k, tuple)))
                self.dropped += 1
        self._items[key] = payload
        self._ready.set()

    async def get(self) -> str:
        while not self._items:
            self._ready.clear()
            await self._ready.wait()
        key, payload = self._items.popitem(last=False)
        if not isinstance(key, tuple):
            self._streamed.popleft()
        return payload


class Client:
    def __init__(self, user_id: uuid.UUID):
        self.user_id = user_id
        self.outbox = Outbox()
        self.job: uuid.UUID | None = None
        self.all_jobs = False
        self.lost = (
            asyncio.Event()
        )  # set when events may have been missed, so the client has to reconnect and reload

    def subscribe(self, job_id: uuid.UUID | None) -> None:
        self.job, self.all_jobs = job_id, job_id is None

    def wants(self, type: str, job_id: str | None) -> bool:
        return (
            type not in STREAM_EVENTS or self.all_jobs or (self.job is not None and job_id == str(self.job))
        )


class LiveHub:
    def __init__(self) -> None:
        self._clients: dict[str, set[Client]] = defaultdict(set)  # by channel
        self._pubsub: PubSub | None = None
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()  # one change to the subscriptions at a time

    async def join(self, user_id: uuid.UUID) -> Client:
        """Start receiving a user's events. Raises RedisError when Redis is down, TooManyClients at the limit."""
        channel, client = channel_for(user_id), Client(user_id)
        async with self._lock:
            if len(self._clients.get(channel, ())) >= CLIENTS_PER_USER:
                raise TooManyClients
            if self._pubsub is None:
                pubsub = get_redis().pubsub(ignore_subscribe_messages=True)
                try:
                    await pubsub.subscribe(KEEPALIVE_CHANNEL)
                except RedisError:
                    await pubsub.aclose()
                    raise
                # A silent reconnect would skip events without anyone noticing. Failing lets _pump tell the clients.
                if pubsub.connection is not None:
                    pubsub.connection.retry = Retry(NoBackoff(), 0)
                self._pubsub = pubsub
                self._task = asyncio.create_task(self._pump(pubsub))
            if channel not in self._clients:
                await self._pubsub.subscribe(channel)
            self._clients[channel].add(client)
        return client

    async def leave(self, client: Client) -> None:
        channel = channel_for(client.user_id)
        async with self._lock:
            members = self._clients.get(channel)
            if members is None:
                return
            members.discard(client)
            if not members:
                del self._clients[channel]
                if self._pubsub is not None:
                    with contextlib.suppress(RedisError):
                        await self._pubsub.unsubscribe(channel)

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._reset()

    async def _pump(self, pubsub: PubSub) -> None:
        """Hand every message to the clients on its channel. On a lost connection, start over and make clients reload."""
        try:
            while True:
                message = await pubsub.get_message(timeout=5.0)
                if message is not None:
                    self._deliver(message["channel"].decode(), message["data"])
        except Exception as exc:  # whatever it was, a hub that stopped listening has to start over
            log.warning("live events interrupted", error=f"{type(exc).__name__}: {exc}")
            await self._reset()

    async def _reset(self) -> None:
        async with self._lock:
            pubsub, self._pubsub = self._pubsub, None
            clients = [client for members in self._clients.values() for client in members]
            self._clients.clear()
        for client in clients:
            client.lost.set()
        if pubsub is not None:
            with contextlib.suppress(RedisError, OSError):
                await pubsub.aclose()

    def _deliver(self, channel: str, raw: bytes) -> None:
        try:
            event: dict[str, Any] = orjson.loads(raw)
            type, job_id, data = event["type"], event.get("job_id"), event.get("data")
        except (orjson.JSONDecodeError, KeyError, TypeError):
            log.warning("unreadable live event", channel=channel)
            return
        subject = data.get("id") if isinstance(data, dict) else None
        payload = raw.decode()
        for client in self._clients.get(channel, ()):
            if client.wants(type, job_id):
                client.outbox.put(type, subject, payload)
