"""Language model providers behind one small interface.

Adding a provider takes one class. Put it in a new file in `omniscrape/llm/providers/`, which is imported automatically:

    from omniscrape.llm.base import Completion, HTTPProvider, register_provider

    @register_provider("acme")
    class AcmeProvider(HTTPProvider):
        title = "Acme"
        default_base_url = "https://api.acme.example"
        requires_key = True
        modes = ("plain",)  # add "schema" and "json" when the API can enforce JSON itself

        def build(self, system, messages, schema, mode):
            body = {"model": self.model, "system": system, "turns": messages}
            return "/v1/generate", {"authorization": f"Bearer {self._key}"}, body

        def read(self, data):
            return Completion(data["output"], data["usage"]["in"], data["usage"]["out"])

Then set OMNI_LLM_PROVIDER=acme and OMNI_LLM_MODEL. Retries, JSON extraction, validation, one repair attempt, usage counts
and error messages are inherited. In "plain" and "json" mode the schema is already part of `system`.

Requests go to the address the administrator configured. They don't pass through the scraper's network guard, because a
local model on localhost is a normal setup.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar, Literal
from urllib.parse import urlsplit

import httpx

from omniscrape.config import Settings
from omniscrape.errors import LLMError
from omniscrape.llm.jsontools import InvalidAnswer, parse_json
from omniscrape.logging import get_logger

log = get_logger(__name__)

Mode = Literal["schema", "json", "plain"]
Message = dict[str, str]  # {"role": "user" | "assistant", "content": text}

_LOOPBACK = re.compile(r"^(localhost|127(\.\d+){3}|\[?::1\]?)$")
_KEY_SHAPED = re.compile(r"\b(sk|pk|gsk|xai|key|AIza)[-_A-Za-z0-9*]{12,}")
_FORMAT_WORDS = re.compile(r"grammar|response_format|\bformat\b|json.?schema", re.I)
_MAX_RETRY_WAIT = 60.0
_REPAIR_ECHO_CHARS = 6000


class LLMConfigError(LLMError):
    """Every further call would fail the same way until an administrator changes the settings."""


@dataclass(slots=True)
class Usage:
    requests: int = 0  # answered by the model
    retries: int = 0
    repairs: int = 0
    errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(slots=True)
class Completion:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    cut_off: bool = False  # the model hit its output or context limit
    refusal: str | None = None


class LLMProvider(ABC):
    name: str = ""
    model: str = ""
    # Asked before the extra call that repairs an unusable answer, so call budgets stay exact. None means always allowed.
    repair_gate: Callable[[], Awaitable[bool]] | None = None

    @abstractmethod
    async def complete_json(self, *, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        """One JSON object that fits `schema`. Raises LLMError for every failure."""

    async def aclose(self) -> None:  # noqa: B027 - optional to override
        """Release connections."""

    @property
    def label(self) -> str:
        return f"{self.name}:{self.model}"

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.label}>"


_registry: dict[str, type[LLMProvider]] = {}


def register_provider(name: str, *aliases: str) -> Callable[[type[LLMProvider]], type[LLMProvider]]:
    def decorate(cls: type[LLMProvider]) -> type[LLMProvider]:
        cls.name = name
        for key in (name, *aliases):
            _registry[key] = cls
        return cls

    return decorate


def provider_names() -> list[str]:
    _load_builtin()
    return sorted({cls.name for cls in _registry.values()})


def get_provider(settings: Settings) -> LLMProvider | None:
    """The configured provider, or None when no model is set up.

    A wrong setting doesn't raise here. The provider's first call reports it, which the planner and the extractor turn into
    a warning while the job carries on with rules.
    """
    if not settings.llm_enabled:
        return None
    _load_builtin()
    name = settings.llm_provider.strip().lower().replace("-", "_")
    cls = _registry.get(name)
    if cls is None:
        return _Unusable(
            name,
            settings.llm_model,
            f'Unknown model provider "{name}". Set OMNI_LLM_PROVIDER to one of: {", ".join(provider_names())}.',
        )
    return cls(settings)  # type: ignore[call-arg]


def _load_builtin() -> None:
    import omniscrape.llm.providers  # noqa: F401


class _Unusable(LLMProvider):
    def __init__(self, name: str, model: str, problem: str):
        self.name, self.model, self._problem = name, model, problem

    async def complete_json(self, *, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        raise LLMConfigError(self._problem)


class HTTPProvider(LLMProvider):
    """Everything providers share. Subclasses describe one request and one response."""

    title: ClassVar[str] = "The model server"
    default_base_url: ClassVar[str] = ""
    requires_key: ClassVar[bool] = (
        False  # only checked for the default address; private gateways may not need one
    )
    modes: ClassVar[tuple[Mode, ...]] = (
        "schema",
        "json",
        "plain",
    )  # tried in order when the server refuses a format
    max_attempts: ClassVar[int] = 3

    def __init__(self, settings: Settings):
        self.model = settings.llm_model.strip()
        self.usage = Usage()
        self.backoff_seconds = 1.0
        self._key = settings.llm_api_key.get_secret_value().strip()
        self._timeout = settings.llm_timeout_seconds
        self._mode = 0
        self._client: httpx.AsyncClient | None = None
        self.base_url = self.clean_base_url(
            (settings.llm_base_url or self.default_base_url).strip().rstrip("/")
        )
        self._problem = self._check_settings(uses_default=not settings.llm_base_url)

    @abstractmethod
    def build(
        self, system: str, messages: list[Message], schema: dict[str, Any], mode: Mode
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        """(path, headers, JSON body) of one request."""

    @abstractmethod
    def read(self, data: dict[str, Any]) -> Completion:
        """The text and token counts in a successful response. KeyError and TypeError are handled by the caller."""

    def clean_base_url(self, url: str) -> str:
        """Hook for forgiving common variations of the address."""
        return url

    def _check_settings(self, *, uses_default: bool) -> str | None:
        parts = urlsplit(self.base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return "OMNI_LLM_BASE_URL is not a web address. It should look like http://localhost:11434."
        if self.requires_key and uses_default and not self._key:
            return f"{self.title} needs an API key. Set OMNI_LLM_API_KEY."
        return None

    # ------------------------------------------------------------------ public interface

    async def complete_json(self, *, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        messages: list[Message] = [{"role": "user", "content": prompt}]
        answer = await self._complete(system, messages, schema)
        try:
            return parse_json(answer.text, schema)
        except InvalidAnswer as exc:
            problem = str(exc)
        if answer.cut_off:
            raise LLMError(
                f"{self.title} stopped before its answer was complete. Use a model with a larger output or context limit, or lower OMNI_LLM_MAX_INPUT_CHARS."
            )
        if self.repair_gate is not None and not await self.repair_gate():
            raise LLMError(
                f"{self.title} sent an answer that could not be used ({problem}), and no model calls are left to ask again."
            )
        self.usage.repairs += 1
        messages += [
            {"role": "assistant", "content": answer.text[:_REPAIR_ECHO_CHARS].strip() or "(empty)"},
            {
                "role": "user",
                "content": f"That answer could not be used: {problem}. Reply with the corrected JSON object only, without any other text.",
            },
        ]
        answer = await self._complete(system, messages, schema)
        try:
            return parse_json(answer.text, schema)
        except InvalidAnswer as exc:
            self.usage.errors += 1
            raise LLMError(f"{self.title} did not send usable JSON after two tries: {exc}.") from exc

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------ requests

    async def _complete(self, system: str, messages: list[Message], schema: dict[str, Any]) -> Completion:
        if self._problem:
            raise LLMConfigError(self._problem)
        index = self._mode
        while True:
            mode = self.modes[index]
            path, headers, body = self.build(self._instructions(system, schema, mode), messages, schema, mode)
            try:
                completion = await self._send(path, headers, body)
            except LLMError as exc:
                if index + 1 < len(self.modes) and _format_refused(exc):
                    index += 1
                    continue
                self.usage.errors += 1
                raise
            self._mode = index  # only a mode that worked is remembered
            self.usage.requests += 1
            self.usage.input_tokens += completion.input_tokens
            self.usage.output_tokens += completion.output_tokens
            if completion.refusal is not None:
                self.usage.errors += 1
                raise LLMError(
                    f"{self.title} declined this request.{_sentence(self._scrub(completion.refusal))}"
                )
            return completion

    def _instructions(self, system: str, schema: dict[str, Any], mode: Mode) -> str:
        text = f"{system}\n\nAnswer with one JSON object and nothing else."
        if mode != "schema":
            text += f" It must fit this JSON Schema:\n{json.dumps(schema, separators=(',', ':'))}"
        return text

    async def _send(self, path: str, headers: dict[str, str], body: dict[str, Any]) -> Completion:
        started = time.monotonic()
        attempt = 0
        while True:
            attempt += 1
            try:
                response = await self._http().post(self.base_url + path, headers=headers, json=body)
            except httpx.TimeoutException:
                # One more try only: a model that is this slow rarely gets faster, and bots hold a lease meanwhile.
                error = LLMError(
                    f"{self.title} did not answer within {self._timeout:g} seconds. Raise OMNI_LLM_TIMEOUT_SECONDS or use a faster model."
                )
                wait = self._backoff(attempt) if attempt < 2 else None
            except (httpx.TransportError, httpx.InvalidURL) as exc:
                error = LLMError(
                    f"Could not reach {self.title} at {self._where()} ({type(exc).__name__}). Check that it is running and that OMNI_LLM_BASE_URL is right."
                )
                wait = self._backoff(attempt)
            else:
                data = _json_object(response)
                if response.is_success and data is not None and not data.get("error"):
                    try:
                        completion = self.read(data)
                    except (KeyError, IndexError, TypeError, AttributeError) as exc:
                        raise LLMError(
                            f"{self.title} sent a response in an unknown format. Check OMNI_LLM_PROVIDER and OMNI_LLM_BASE_URL."
                        ) from exc
                    log.debug(
                        "model_call",
                        provider=self.name,
                        model=self.model,
                        seconds=round(time.monotonic() - started, 2),
                        attempts=attempt,
                    )
                    return completion
                error, wait = self._failure(response, data, attempt)
            if wait is None or attempt >= self.max_attempts:
                raise error
            self.usage.retries += 1
            log.info(
                "model_retry",
                provider=self.name,
                model=self.model,
                attempt=attempt,
                wait=round(wait, 2),
                status=error.status_code,
            )
            await asyncio.sleep(wait)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            timeout = httpx.Timeout(self._timeout, connect=min(10.0, self._timeout))
            # Proxy settings apply to hosted APIs, not to a model on this machine. Redirects are refused because they
            # would carry the key to another address.
            local = bool(_LOOPBACK.match(urlsplit(self.base_url).hostname or ""))
            self._client = httpx.AsyncClient(timeout=timeout, trust_env=not local, follow_redirects=False)
        return self._client

    def _backoff(self, attempt: int) -> float:
        return min(20.0, self.backoff_seconds * 2 ** (attempt - 1)) * random.uniform(0.75, 1.25)

    def _failure(
        self, response: httpx.Response, data: dict[str, Any] | None, attempt: int
    ) -> tuple[LLMError, float | None]:
        """What went wrong, and how long to wait before another try (None: don't try again)."""
        status, detail = response.status_code, _sentence(self._scrub(_error_detail(response, data)))
        if response.is_success:  # some gateways report upstream errors inside a 200
            code = data["error"].get("code") if data and isinstance(data.get("error"), dict) else None
            if data is None:
                return LLMConfigError(
                    f"{self.title} at {self._where()} did not answer with JSON. Check OMNI_LLM_BASE_URL.",
                    status_code=status,
                ), None
            status = code if isinstance(code, int) and 400 <= code < 600 else 502
        if status in (401, 403):
            return LLMConfigError(
                f"{self.title} rejected the API key (HTTP {status}). Check OMNI_LLM_API_KEY.{detail}",
                status_code=status,
            ), None
        if status == 402:
            return LLMConfigError(
                f"{self.title} reports a billing problem (HTTP 402).{detail}", status_code=status
            ), None
        if status == 404:
            return LLMConfigError(
                f'{self.title} has no model "{self.model}" at {self._where()} (HTTP 404). Check OMNI_LLM_MODEL and OMNI_LLM_BASE_URL.{detail}',
                status_code=status,
            ), None
        if 300 <= status < 400:
            return LLMConfigError(
                f"{self._where()} redirects elsewhere (HTTP {status}). Set OMNI_LLM_BASE_URL to the final address.",
                status_code=status,
            ), None
        if status == 429:
            error = LLMError(f"{self.title} is limiting requests (HTTP 429).{detail}", status_code=status)
        elif status >= 500 or status in (408, 409):
            error = LLMError(f"{self.title} had a server error (HTTP {status}).{detail}", status_code=status)
            if status >= 500 and _format_refused(error):
                return error, None
        else:
            return LLMError(
                f"{self.title} refused the request (HTTP {status}).{detail}", status_code=status
            ), None
        if response.headers.get("x-should-retry", "").lower() == "false":
            return error, None
        error.retry_after = _retry_after(response)
        if error.retry_after is not None:
            return error, error.retry_after if error.retry_after <= _MAX_RETRY_WAIT else None
        return error, self._backoff(attempt)

    def _where(self) -> str:
        """The address without credentials or a path, safe to show."""
        parts = urlsplit(self.base_url)
        return f"{parts.scheme}://{parts.hostname}" + (f":{parts.port}" if parts.port else "")

    def _scrub(self, text: str) -> str:
        if self._key:
            text = text.replace(self._key, "***")
        return _KEY_SHAPED.sub("***", text)


def _format_refused(error: LLMError) -> bool:
    status = error.status_code or 0
    return status in (400, 422) or (status >= 500 and bool(_FORMAT_WORDS.search(error.message)))


def _json_object(response: httpx.Response) -> dict[str, Any] | None:
    try:
        data = response.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _error_detail(response: httpx.Response, data: dict[str, Any] | None) -> str:
    if data is None:
        return "" if "html" in response.headers.get("content-type", "") else response.text[:300]
    error = data.get("error", data)
    text = (error.get("message") or error.get("detail") or "") if isinstance(error, dict) else error
    return text if isinstance(text, str) else json.dumps(text)


def _sentence(text: str) -> str:
    """Server text as a trailing sentence: one line, short, with a full stop."""
    text = " ".join(text.split())
    if not text:
        return ""
    text = text if len(text) <= 300 else text[:297].rstrip() + "..."
    return f" It said: {text}" + ("" if text[-1] in ".!?" else ".")


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "").strip()
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, TypeError):
        return None
