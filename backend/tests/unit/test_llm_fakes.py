"""A local HTTP server that speaks each provider's real protocol and refuses what the real one refuses.

Other test modules import `FakeModel` from here. The tests at the bottom keep the fake itself honest.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest

from omniscrape.config import Settings

SECRET = "sk-test-very-secret-key-123456"


@dataclass
class Reply:
    """A raw HTTP answer instead of a model answer."""

    status: int
    body: Any = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    delay: float = 0


@dataclass
class Call:
    path: str
    headers: dict[str, str]
    body: dict[str, Any]

    @property
    def text(self) -> str:
        """Everything the model was shown."""
        return json.dumps(self.body, ensure_ascii=False)


Answer = dict | list | str | Reply | Callable[[Call], Any]


class FakeModel:
    """`answers` are used in order and the last one repeats. A dict is sent as JSON text."""

    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self.calls: list[Call] = []
        self.refused_formats: set[str] = set()  # "json_schema", "json_object", "schema", "json"
        self.finish: str | None = None
        self.url = ""
        self._lock = threading.Lock()

    def next_answer(self, call: Call) -> Any:
        with self._lock:
            self.calls.append(call)
            answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return answer(call) if callable(answer) else answer

    def settings(self, provider: str, **values: Any) -> Settings:
        base = {"openai_compatible": "/v1", "gemini": "/v1beta"}.get(provider, "")
        defaults = {
            "llm_provider": provider,
            "llm_model": "test-model",
            "llm_base_url": self.url + base,
            "llm_api_key": SECRET,
            "llm_timeout_seconds": 5,
        }
        return Settings(secret_key="x" * 40, _env_file=None, **{**defaults, **values})


def _openai(fake: FakeModel, call: Call) -> Any:
    body = call.body
    if not body.get("model") or not all(
        m["role"] in ("system", "user", "assistant") for m in body["messages"]
    ):
        return Reply(400, {"error": {"message": "Bad request"}})
    kind = (body.get("response_format") or {}).get("type")
    if kind in fake.refused_formats:
        return Reply(
            400,
            {
                "error": {
                    "message": f"response_format type {kind} is unavailable now",
                    "type": "invalid_request_error",
                }
            },
        )
    if kind == "json_object" and "json" not in call.text.lower():
        return Reply(400, {"error": {"message": "'messages' must contain the word 'json'"}})
    return lambda text: {
        "id": "chatcmpl-1", "object": "chat.completion", "model": body["model"],
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": fake.finish or "stop"}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }  # fmt: skip


def _ollama(fake: FakeModel, call: Call) -> Any:
    body = call.body
    if body.get("stream") is not False:
        return Reply(500, {"error": "the test server doesn't stream"})
    kind = "schema" if isinstance(body.get("format"), dict) else body.get("format")
    if kind in fake.refused_formats:
        return Reply(
            400,
            {"error": "json: cannot unmarshal object into Go struct field ChatRequest.format of type string"},
        )
    return lambda text: {
        "model": body["model"], "created_at": "2026-01-01T00:00:00Z", "message": {"role": "assistant", "content": text},
        "done": True, "done_reason": fake.finish or "stop", "prompt_eval_count": 11, "eval_count": 7,
    }  # fmt: skip


def _gemini(fake: FakeModel, call: Call) -> Any:
    body = call.body
    if call.headers.get("x-goog-api-key") != SECRET:
        return Reply(
            403,
            {
                "error": {
                    "code": 403,
                    "message": "Method doesn't allow unregistered callers",
                    "status": "PERMISSION_DENIED",
                }
            },
        )
    if any(c["role"] not in ("user", "model") for c in body["contents"]):
        return Reply(400, {"error": {"code": 400, "message": "Please use a valid role: user, model."}})
    config = body.get("generationConfig", {})
    if "responseJsonSchema" in config and "json_schema" in fake.refused_formats:
        return Reply(400, {"error": {"code": 400, "message": 'Unknown name "responseJsonSchema"'}})
    return lambda text: {
        "candidates": [{"content": {"role": "model", "parts": [{"text": "thinking...", "thought": True}, {"text": text}]}, "finishReason": fake.finish or "STOP"}],
        "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 4, "thoughtsTokenCount": 3},
    }  # fmt: skip


@contextmanager
def running_model() -> Iterator[FakeModel]:
    fake = FakeModel()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            call = Call(self.path, {k.lower(): v for k, v in self.headers.items()}, body)
            protocol = (
                _openai if self.path == "/v1/chat/completions"
                else _ollama if self.path == "/api/chat"
                else _gemini if self.path.startswith("/v1beta/models/") and self.path.endswith(":generateContent")
                else None
            )  # fmt: skip
            if protocol is None:
                fake.calls.append(call)
                return self._send(Reply(404, {"error": {"message": f"No route {self.path}"}}))
            wrap = protocol(fake, call)
            if isinstance(wrap, Reply):
                fake.calls.append(call)
                return self._send(wrap)
            answer = fake.next_answer(call)
            if not isinstance(answer, Reply):
                answer = Reply(200, wrap(answer if isinstance(answer, str) else json.dumps(answer)))
            return self._send(answer)

        def _send(self, reply: Reply) -> None:
            time.sleep(reply.delay)
            payload = reply.body if isinstance(reply.body, bytes) else json.dumps(reply.body).encode()
            try:
                self.send_response(reply.status)
                for name, value in {
                    "content-type": "application/json",
                    "content-length": str(len(payload)),
                    **reply.headers,
                }.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the client gave up, as it should in the timeout test

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def fake() -> Iterator[FakeModel]:
    with running_model() as model:
        yield model


def test_the_fake_gemini_refuses_what_the_real_one_refuses(fake: FakeModel):
    fake.answers = [{"ok": True}]
    path, headers = "/v1beta/models/test:generateContent", {"x-goog-api-key": SECRET}
    good = {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}
    with httpx.Client(base_url=fake.url, trust_env=False) as client:
        assert client.post(path, headers=headers, json=good).status_code == 200
        assert client.post(path, json=good).status_code == 403
        wrong_role = {"contents": [{"role": "assistant", "parts": [{"text": "hi"}]}]}
        assert client.post(path, headers=headers, json=wrong_role).status_code == 400
