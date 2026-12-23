"""Ollama's own API, which can hold a model to a JSON Schema and lets us size the context window."""

from __future__ import annotations

from typing import Any

from omniscrape.llm.base import Completion, HTTPProvider, Message, Mode, register_provider

_CONTEXT_SIZES = (4096, 8192, 16_384, 32_768, 65_536)
_ANSWER_TOKENS = 3000


@register_provider("ollama")
class OllamaProvider(HTTPProvider):
    title = "Ollama"
    default_base_url = "http://localhost:11434"

    def clean_base_url(self, url: str) -> str:
        return url.removesuffix("/chat").removesuffix("/api").removesuffix("/v1")

    def _instructions(self, system: str, schema: dict[str, Any], mode: Mode) -> str:
        # Ollama enforces the schema but doesn't show it to the model, so it always goes into the instructions too.
        return super()._instructions(system, schema, "json")

    def build(
        self, system: str, messages: list[Message], schema: dict[str, Any], mode: Mode
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        # Ollama silently drops whatever doesn't fit its default window. A few fixed sizes avoid reloading the model.
        needed = (len(system) + sum(len(m["content"]) for m in messages)) // 3 + _ANSWER_TOKENS
        context = next((size for size in _CONTEXT_SIZES if size >= needed), _CONTEXT_SIZES[-1])
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": False,
            "options": {"temperature": 0, "num_ctx": context},
        }
        if mode != "plain":
            body["format"] = schema if mode == "schema" else "json"
        return "/api/chat", {"authorization": f"Bearer {self._key}"} if self._key else {}, body

    def read(self, data: dict[str, Any]) -> Completion:
        return Completion(
            data["message"]["content"] or "",
            data.get("prompt_eval_count") or 0,
            data.get("eval_count") or 0,
            cut_off=data.get("done_reason") == "length",
        )
