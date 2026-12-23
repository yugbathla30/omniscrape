"""Language model access: a provider registry, JSON handling, and page extraction with a model."""

from omniscrape.llm.base import LLMProvider, get_provider, register_provider

__all__ = ["LLMProvider", "get_provider", "register_provider"]
