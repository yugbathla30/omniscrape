"""Which bot types exist and what each consumes.

To add one: subclass `bots.base.Bot`, decorate it with `@register`, and add its module to `BUILT_IN`. If it needs its
own kind of work, use any new string in `consumes` and have another bot add targets of that kind. No migration is needed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from omniscrape.bots.base import Bot


@dataclass(frozen=True, slots=True)
class BotSpec:
    type: str
    label: str
    description: str
    consumes: tuple[str, ...]
    uses_network: bool
    needs_browser: bool
    order: int
    cls: type[Bot]


BUILT_IN = ("discovery", "browser", "api", "document", "structured", "media", "validation")

_REGISTRY: dict[str, BotSpec] = {}


def _load() -> None:
    for module in BUILT_IN:
        import_module(f"omniscrape.bots.{module}")


def register(
    *,
    type: str,
    label: str,
    description: str,
    consumes: tuple[str, ...] = (),
    uses_network: bool = False,
    needs_browser: bool = False,
    order: int = 100,
) -> Callable[[type[Bot]], type[Bot]]:
    def decorate(cls: type[Bot]) -> type[Bot]:
        if type in _REGISTRY:
            raise ValueError(f"Bot type {type!r} is already registered")
        _REGISTRY[type] = BotSpec(type, label, description, consumes, uses_network, needs_browser, order, cls)
        return cls

    return decorate


def specs() -> list[BotSpec]:
    _load()
    return sorted(_REGISTRY.values(), key=lambda s: s.order)


def spec_for(bot_type: str) -> BotSpec:
    _load()
    try:
        return _REGISTRY[bot_type]
    except KeyError:
        raise ValueError(f"Unknown bot type: {bot_type}") from None
