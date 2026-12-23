"""Google's Gemini API through generateContent."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlsplit

from omniscrape.llm.base import Completion, HTTPProvider, Message, Mode, register_provider

_BLOCKED = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "LANGUAGE"}


@register_provider("gemini", "google")
class GeminiProvider(HTTPProvider):
    title = "The Gemini API"
    default_base_url = "https://generativelanguage.googleapis.com/v1beta"
    requires_key = True

    def clean_base_url(self, url: str) -> str:
        return url if urlsplit(url).path.strip("/") else f"{url}/v1beta"

    def build(
        self, system: str, messages: list[Message], schema: dict[str, Any], mode: Mode
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        roles = {"user": "user", "assistant": "model"}
        config: dict[str, Any] = {}
        if mode != "plain":
            config["responseMimeType"] = "application/json"
        if mode == "schema":
            config["responseJsonSchema"] = schema
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": roles[m["role"]], "parts": [{"text": m["content"]}]} for m in messages],
            "generationConfig": config,
        }
        model = quote(self.model.removeprefix("models/"), safe="")
        # The key goes in a header, not in the query string, so it can't end up in access logs.
        return f"/models/{model}:generateContent", {"x-goog-api-key": self._key}, body

    def read(self, data: dict[str, Any]) -> Completion:
        usage = data.get("usageMetadata") or {}
        tokens = (
            usage.get("promptTokenCount") or 0,
            (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0),
        )
        if blocked := (data.get("promptFeedback") or {}).get("blockReason"):
            return Completion("", *tokens, refusal=f"Reason: {blocked}")
        candidate = data["candidates"][0]
        reason = candidate.get("finishReason")
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
        return Completion(
            text,
            *tokens,
            cut_off=reason == "MAX_TOKENS",
            refusal=f"Reason: {reason}" if reason in _BLOCKED else None,
        )
