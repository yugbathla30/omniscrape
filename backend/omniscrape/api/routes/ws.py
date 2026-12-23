from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from typing import Any, Literal

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError
from redis.exceptions import RedisError
from sqlalchemy import select
from starlette.websockets import WebSocketState

from omniscrape.api.deps import SESSION_COOKIE, authenticate, bearer_token
from omniscrape.api.live import Client, LiveHub, TooManyClients
from omniscrape.api.origins import origin_allowed
from omniscrape.db.models import ScrapingJob
from omniscrape.db.session import session_factory

router = APIRouter()

AUTH_SECONDS = 5.0
PING_SECONDS = 20.0
MAX_MESSAGE = 4096
# Close codes from RFC 6455 and the IANA registry.
POLICY, TOO_BIG, RESTART, TRY_LATER = 1008, 1009, 1012, 1013


class AuthMessage(BaseModel):
    type: Literal["auth"]
    token: str = Field(max_length=MAX_MESSAGE)


class SubscribeMessage(BaseModel):
    type: Literal["subscribe"]
    job_id: uuid.UUID | None


class Closed(Exception):
    """End the connection for a reason the client gets to see."""

    def __init__(self, code: int, reason: str):
        super().__init__(reason)
        self.code, self.reason = code, reason


async def _read(socket: WebSocket) -> str:
    text = await socket.receive_text()
    if len(text) > MAX_MESSAGE:
        raise Closed(TOO_BIG, "Message is too long")
    return text


async def _signed_in(raw: str | None) -> uuid.UUID | None:
    async with session_factory()() as session:
        identity = await authenticate(session, raw)
        return identity[0].id if identity else None


async def _authenticate(socket: WebSocket) -> tuple[uuid.UUID, str]:
    """The cookie or bearer header when there is a valid one, else the first message."""
    # A client that sends no Origin isn't a browser, so a cookie from it proves nothing about who sent it.
    raw = bearer_token(socket) or (socket.cookies.get(SESSION_COOKIE) if "origin" in socket.headers else None)
    if raw and (user_id := await _signed_in(raw)):
        return user_id, raw
    try:
        async with asyncio.timeout(AUTH_SECONDS):
            message = AuthMessage.model_validate_json(await _read(socket))
    except TimeoutError:
        raise Closed(POLICY, "Sign in within 5 seconds") from None
    except ValidationError:
        raise Closed(POLICY, "Sign in first") from None
    if user_id := await _signed_in(message.token):
        return user_id, message.token
    raise Closed(POLICY, "The session has ended. Sign in again")


async def _listen(socket: WebSocket, client: Client) -> None:
    """Handle what the client sends. Ends when it disconnects."""
    while True:
        text = await _read(socket)
        try:
            message = SubscribeMessage.model_validate_json(text)
        except ValidationError:
            client.outbox.put(
                "error", None, _event("error", detail='Send {"type": "subscribe", "job_id": "<id>" or null}.')
            )
            continue
        if message.job_id is not None and not await _owns(client.user_id, message.job_id):
            client.outbox.put("error", None, _event("error", detail="Job not found."))
            continue
        client.subscribe(message.job_id)
        client.outbox.put(
            "subscribed", None, _event("subscribed", job_id=str(message.job_id) if message.job_id else None)
        )


async def _owns(user_id: uuid.UUID, job_id: uuid.UUID) -> bool:
    async with session_factory()() as session:
        return (
            await session.scalar(
                select(ScrapingJob.id).where(ScrapingJob.id == job_id, ScrapingJob.owner_id == user_id)
            )
            is not None
        )


async def _send(socket: WebSocket, client: Client) -> None:
    while True:
        await socket.send_text(await client.outbox.get())


async def _keep_alive(socket: WebSocket, client: Client, token: str) -> None:
    """Ping, and end the connection once the session behind it has ended."""
    while True:
        await asyncio.sleep(PING_SECONDS)
        if await _signed_in(token) != client.user_id:
            raise Closed(POLICY, "The session has ended. Sign in again")
        client.outbox.put("ping", None, _event("ping"))


async def _lost(client: Client) -> None:
    await client.lost.wait()
    raise Closed(RESTART, "Live updates were interrupted. Reconnect and reload")


def _event(type: str, **fields: Any) -> str:
    return json.dumps({"type": type, **fields})


@router.websocket("/ws")
async def live(socket: WebSocket) -> None:
    if "origin" in socket.headers and not origin_allowed(socket.headers):
        await socket.close(POLICY, "This site is not allowed")  # before accepting, so the browser gets a 403
        return
    await socket.accept()
    hub: LiveHub = socket.app.state.live
    client: Client | None = None
    try:
        user_id, token = await _authenticate(socket)
        client = await hub.join(user_id)
        await socket.send_text(_event("ready"))
        await _run(
            _listen(socket, client), _send(socket, client), _keep_alive(socket, client, token), _lost(client)
        )
    except WebSocketDisconnect:
        pass
    except Closed as exc:
        await _close(socket, exc.code, exc.reason)
    except TooManyClients:
        await _close(socket, TRY_LATER, "Too many open dashboards. Close one and try again")
    except RedisError:
        await _close(socket, TRY_LATER, "Live updates are not available right now")
    finally:
        if client is not None:
            await hub.leave(client)


async def _run(*parts: Any) -> None:
    """Run until one part ends, then cancel the rest and pass on how it ended."""
    tasks = [asyncio.create_task(part) for part in parts]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _close(socket: WebSocket, code: int, reason: str) -> None:
    if socket.application_state == WebSocketState.CONNECTED:
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await socket.close(code, reason)
