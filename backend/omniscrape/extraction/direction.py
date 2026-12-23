"""Signs that a page only shows with an arrow or a class name.

Many price tables write a fall of 6.7% as "6.7%" beside a red arrow. Read as text, a fall and a rise look alike. This puts the minus
sign into the parsed tree, once, before any extractor reads it. Only percentages are changed, and only where the markup says in words that
the value went down: colours prove nothing, and a price can be marked "down" while it is not a negative number.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from omniscrape.extraction.text import tokens

ICON_FONT = re.compile(r"[\ue000-\uf8ff\U000f0000-\U0010fffd]+")
FALL_ARROWS = "▼↓↘⬇🔻⭣🡇"
RISE_ARROWS = "▲↑↗⬆🔺⭡🡅"

_FALLS = frozenset(
    ["down", "negative", "neg", "loss", "decrease", "decreased", "decreasing", "decline", "declined", "bearish", "falling"]
)  # fmt: skip
_RISES = frozenset(["up", "positive", "pos", "gain", "increase", "increased", "bullish", "rising"])
# Words that give "down" another meaning: menus, sorting, files.
_OTHER = frozenset(
    [
        "dropdown", "chevron", "menu", "toggle", "select", "scroll", "sort", "sortable", "sorted", "sorting", "expand", "collapse", "collapsed",
        "accordion", "slide", "drop", "count", "break", "drill", "up", "positive", "vote", "thumb", "thumbs", "key", "page", "shut", "stop", "profit", "payment", "scaled", "scale", "margin", "space", "inset", "top", "left", "index", "offset", "indent",
    ]
)  # fmt: skip
_LABEL = (
    _FALLS
    | _RISES
    | {
        "arrow",
        "icon",
        "price",
        "change",
        "trend",
        "trending",
        "triangle",
        "caret",
        "percent",
        "is",
        "by",
        "indicator",
    }
)
_HINT = re.compile(
    r"down|negative|\bneg\b|loss|decreas|declin|bearish|falling|[" + FALL_ARROWS + RISE_ARROWS + "]", re.I
)
_ATTRIBUTES = (
    "class",
    "aria-label",
    "title",
    "alt",
    "name",
    "href",
    "{http://www.w3.org/1999/xlink}href",
    "icon",
)
_CANDIDATES = "//*[" + " or ".join(
    f"@*[contains(., '{word}')]"
    for word in ("down", "Down", "DOWN", "egative", "neg", "oss", "ecreas", "eclin", "earish", "alling")
) + "]"  # fmt: skip
_ARROW_TEXT = (
    "//text()[" + " or ".join(f"contains(., '{arrow}')" for arrow in FALL_ARROWS + RISE_ARROWS) + "]/.."
)
_NUMBER = r"(?P<number>\d[\d,]*(?:\.\d+)?|\.\d+)(?=\s?%)"
_PERCENT = re.compile(r"(?P<before>^|[\s(\[])" + _NUMBER)
_AFTER_FALL = re.compile(rf"(?P<before>[{FALL_ARROWS}]\s*)" + _NUMBER)
_ENDS_IN_PERCENT = re.compile(r"%\s*\)?\s*$")
_SIGNED = re.compile(r"[-+−–]\s?[$€£₹¥]?\s?\d")
_ARROW_NUMBER = re.compile(rf"[{FALL_ARROWS}{RISE_ARROWS}]\s*(?=[-\d.]+\s?%)")
_LONE_ARROW = re.compile(rf"\s*[{FALL_ARROWS}{RISE_ARROWS}]\s*")
_CELLS = frozenset(["td", "th", "li", "tr", "dd", "p", "body", "table", "main", "section", "article"])
_SHORT = 80


def mark_falls(tree: Any, source: str) -> None:
    """Write "-6.7%" where the page shows "6.7%" with a mark for falling."""
    if "%" not in source or not _HINT.search(source):
        return
    for element in tree.xpath(_CANDIDATES)[:20_000]:
        if _falls(element):
            _sign(element)
    for element in tree.xpath(_ARROW_TEXT)[:20_000]:
        _read_arrows(element)
    if ICON_FONT.search(source) or "&#" in source:
        for element in tree.iter():
            # An icon that is known to mean a rise needs no further thought. The ones left over are reported by the table reader.
            if element.text and ICON_FONT.fullmatch(element.text.strip()) and _rises(element):
                element.text = ""


def _read_arrows(element: Any) -> None:
    """ "▼ 2.3%" in one piece, or an arrow in an element of its own."""
    text = element.text or ""
    if _LONE_ARROW.fullmatch(text) and not len(element):
        if text.strip() in FALL_ARROWS:
            _sign(element)
        element.text = ""
        return
    for owner, kind in [(element, "text"), *((child, "tail") for child in element)]:
        text = getattr(owner, kind) or ""
        if _ARROW_NUMBER.search(text):
            setattr(owner, kind, _ARROW_NUMBER.sub("", _AFTER_FALL.sub(_minus, text)))


def _falls(element: Any) -> bool:
    return any(words & _FALLS and not words & _OTHER for words in _names(element))


def _rises(element: Any) -> bool:
    around = [element] if element.getparent() is None else [element, element.getparent()]
    return any(words & _RISES for part in around for words in _names(part))


def _names(element: Any) -> Iterator[set[str]]:
    """The words of each class and label, one set for each.

    A class name says what an element is. A label is a sentence, so it only counts when the whole of it is about the direction: "Down" and
    "price down" do, "Down payment" doesn't.
    """
    for name, value in element.attrib.items():
        if name not in _ATTRIBUTES and not name.startswith("data-"):
            continue
        if name.endswith("href") and element.tag != "use":
            continue  # where a link goes says nothing about the number in it
        for part in value[:600].split() if name == "class" else (value[:120],):
            words = {word.lower() for word in tokens(part)}
            if name in ("aria-label", "title", "alt") and not words <= _LABEL:
                continue
            yield words


def _sign(mark: Any) -> None:
    inside = list(_slots(mark))
    if any("%" in (getattr(e, kind) or "") for e, kind in inside):
        text = " ".join(getattr(e, kind) or "" for e, kind in inside)
        if len(text) <= _SHORT and len(re.findall(r"[^\W\d_]{2,}", text)) <= 3:  # a value, not a sentence
            _apply(inside, every=True)
        return
    if any(character.isalnum() for e, kind in inside for character in getattr(e, kind) or ""):
        return  # words, as in "a loss of 20%"
    # The mark is an icon. The number stands after it, or before it, in the smallest piece of the page around both.
    scope = mark
    for _ in range(3):
        if scope.tag in _CELLS or scope.getparent() is None:
            return
        scope = scope.getparent()
        slots = list(_slots(scope))
        text = "".join(getattr(e, kind) or "" for e, kind in slots)
        if len(text) > _SHORT:
            return
        if "%" not in text:
            continue
        own = {id(e) for e in mark.iter()}
        at = next(i for i, (e, kind) in enumerate(slots) if e is mark and kind == "text")
        after = [slot for slot in slots[at:] if id(slot[0]) not in own or slot == (mark, "tail")]
        if not _apply(after, every=False):
            before = [slot for slot in reversed(slots[:at]) if (getattr(*slot) or "").strip()]
            if before and _ENDS_IN_PERCENT.search(getattr(*before[0])):
                _apply(before[:1], every=False)
        return


def _slots(root: Any) -> Iterator[tuple[Any, str]]:
    """Every place that holds text inside an element, in reading order."""
    yield root, "text"
    for child in root:
        if isinstance(child.tag, str) and child.tag not in ("script", "style"):
            yield from _slots(child)
        yield child, "tail"


def _apply(slots: list[tuple[Any, str]], *, every: bool) -> bool:
    """Sign all percentages, or the first one if nothing but signs and other numbers stands before it."""
    done = False
    for element, kind in slots:
        text = getattr(element, kind) or ""
        if not text.strip():
            continue
        if _SIGNED.search(text):
            return True
        match = _PERCENT.search(text)
        if not every and any(map(str.isalpha, text[: match.start()] if match else text)):
            return True  # words in between: the number belongs to them and not to the icon
        fresh, count = _PERCENT.subn(_minus, text, count=0 if every else 1)
        if count:
            setattr(element, kind, fresh)
            done = True
            if not every:
                return True
    return done


def _minus(match: re.Match[str]) -> str:
    before, number = match["before"], match["number"]
    zero = not number.strip("0.,")
    return f"{before}{'' if zero else '-'}{number}"
