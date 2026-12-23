"""Chat completions: OpenAI, vLLM, LM Studio, llama.cpp, Groq, OpenRouter, Ollama's /v1 and most gateways."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from omniscrape.llm.base import Completion, HTTPProvider, Message, Mode, register_provider
from omniscrape.llm.jsontools import is_strict


@register_provider("openai_compatible", "openai")
class OpenAICompatibleProvider(HTTPProvider):
    title = "The model server"
    default_base_url = "https://api.openai.com/v1"
    requires_key = True

    def clean_base_url(self, url: str) -> str:
        url = url.removesuffix("/chat/completions")
        # Local servers are often given as host and port only. All of them serve this API under /v1.
        return url if urlsplit(url).path.strip("/") else f"{url}/v1"

    def build(
        self, system: str, messages: list[Message], schema: dict[str, Any], mode: Mode
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        # No temperature or token limit: reasoning models reject the first and disagree on the name of the second.
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": False,
        }
        if mode == "schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": is_strict(schema), "schema": schema},
            }
        elif mode == "json":
            body["response_format"] = {"type": "json_object"}
        return "/chat/completions", {"authorization": f"Bearer {self._key}"} if self._key else {}, body

    def read(self, data: dict[str, Any]) -> Completion:
        choice = data["choices"][0]
        message, usage = choice["message"], data.get("usage") or {}
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if part.get("type") in ("text", "output_text")
            )
        reason = choice.get("finish_reason")
        refusal = message.get("refusal") or (
            "The content was filtered." if reason == "content_filter" else None
        )
        return Completion(
            content,
            usage.get("prompt_tokens") or 0,
            usage.get("completion_tokens") or 0,
            cut_off=reason == "length",
            refusal=refusal,
        )
