"""Break a block of a page into facts: short pieces of text or attributes, with everything the page says about each one.

A fact knows its position in the block (`key`, comparable between similar blocks), the class names, itemprops and icons
that describe it, and its label when the page prints one ("Location: Berlin", <dt>/<dd>, <th>/<td>, a heading).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache

from omniscrape.extraction import values
from omniscrape.extraction.dom import CHROME, HEADINGS, Node, class_names
from omniscrape.extraction.schema_match import (
    FieldProfile,
    SchemaProfile,
    is_known_label,
    match,
    split_label,
)
from omniscrape.extraction.text import clean, tokens
from omniscrape.extraction.vocab import core_words, families_match, family_of_words, identify

_TEST_ATTRS = (
    "data-testid",
    "data-test",
    "data-test-id",
    "data-qa",
    "data-cy",
    "data-field",
    "data-automation",
    "data-automation-id",
    "data-automationid",
    "data-hook",
    "data-role",
    "data-element",
    "data-item",
    "slot",
)
_LABEL_ATTRS = ("data-label", "data-th", "data-title", "data-column", "data-header", "data-name")
_DATA_SKIP = re.compile(
    r"^data-(?:v-|react|testid|test|qa|cy|toggle|target|bs-|aos|src|srcset|index|key|track|ga|gtm|analytics|event|action|component|controller|hook|automation|label|th|title|column|header|name|field|role|sizes|bg|lazy|slick|swiper|turbo|hydrate|node|expanded|original|state)",
    re.I,
)
_LABEL_CLASS = re.compile(
    r"(?:^|[\s_-])(?:label|term|key|dt|caption|field-name|attr(?:ibute)?-name|spec-name|prop(?:erty)?-name|sr-only|visually-hidden|visuallyhidden|screen-reader-text)(?:$|[\s_-])",
    re.I,
)
SEPARATORS = re.compile(r"\s*[·•|‧∙]\s*|\s+[–—-]\s+|\s{2,}/\s{2,}|\s/\s")
_ICONS: tuple[tuple[frozenset[str], str], ...] = (
    (frozenset(["marker", "pin", "location", "place", "geo", "map", "mappin"]), "location"),
    (frozenset(["building", "company", "business", "corporate", "apartment"]), "company"),
    (frozenset(["calendar", "date", "event"]), "date"),
    (frozenset(["envelope", "mail", "email"]), "email"),
    (frozenset(["phone", "telephone", "mobile", "call"]), "phone"),
    (frozenset(["dollar", "money", "euro", "cash", "wallet", "coin", "coin", "salary", "payment", "banknote", "currency", "usd", "pound"]), "salary"),
    (frozenset(["globe", "website", "www"]), "website"),
)  # fmt: skip
_NOT_ICON = frozenset(["logo", "photo", "avatar", "product", "thumb", "thumbnail"])
_PLACEHOLDER = re.compile(
    r"^(?:data:|about:)|(?:blank|spacer|placeholder|pixel|transparent|lazy|loading)\.(?:gif|png|svg)", re.I
)
_VALUES_NOT_LABELS = frozenset(
    {
        "remote",
        "in stock",
        "work from home",
        "remote work",
        "senior",
        "shop",
        "store",
        "team",
        "free",
        "contract",
    }
)
MAX_FACT_TEXT = 6000
_CURRENCY = "$€£¥₹₩"

Hint = tuple[str, float]


@dataclass(slots=True)
class Fact:
    key: str
    text: str
    node: Node
    attr: str = (
        ""  # empty for visible text, else href, src, datetime, mailto, tel, content, data, aria, rating
    )
    hints: tuple[Hint, ...] = ()
    label: str = ""
    heading: int = 0
    composite: bool = False  # the text comes from several elements
    segment: bool = False  # part of a longer line such as "Acme · Berlin · Full-time"
    link_text: str = ""
    order: int = 0


@lru_cache(maxsize=16384)
def _hints_of(klass: str, ident: str, itemprop: str, tests: str, rel: str) -> tuple[Hint, ...]:
    hints: list[Hint] = [(name, 1.0) for name in itemprop.split()]
    hints += [(name, 0.95) for name in tests.split("\n") if name]
    hints += [(name, 0.9) for name in class_names(klass)]
    if ident and not re.search(r"\d{2}", ident):
        hints.append((ident, 0.7))
    if "author" in rel:
        hints.append(("author", 0.9))
    if "tag" in rel.split():
        hints.append(("tag", 0.8))
    return tuple(hints[:12])


def hints_of(node: Node) -> tuple[Hint, ...]:
    el = node.el
    attrib = el.attrib
    if not attrib:
        return ()
    tests = (
        "\n".join(attrib[name][:80] for name in _TEST_ATTRS if name in attrib)
        if len(attrib) > (1 if node.klass else 0)
        else ""
    )
    return _hints_of(node.klass, node.id, attrib.get("itemprop", ""), tests, attrib.get("rel", ""))


def icon_word(node: Node) -> str:
    """What an icon stands for: "fa-map-marker" -> location."""
    if node.size or node.tag not in ("i", "svg", "img", "span", "em", "use"):
        return ""
    source = f"{node.klass} {node.get('alt')}" if node.tag == "img" else node.klass
    words = set(tokens(source[:200]))
    if words & _NOT_ICON or (
        node.tag == "img" and "icon" not in words and "icon" not in node.get("src").lower()
    ):
        return ""
    return next((meaning for names, meaning in _ICONS if words & names), "")


def image_source(node: Node) -> str:
    """Address of the real picture behind lazy loading."""
    for name in ("data-src", "data-original", "data-lazy-src", "data-lazy", "data-image", "src"):
        value = node.get(name).strip()
        if value and not _PLACEHOLDER.search(value[:200]):
            return value
    for name in ("srcset", "data-srcset"):
        if value := node.get(name):
            return best_of_srcset(value)
    return ""


def best_of_srcset(value: str) -> str:
    best, width = "", -1.0
    for match_ in re.finditer(
        r"([^\s,]\S{0,2000}?)(?:\s+(\d{1,5}(?:\.\d+)?)[wx])?\s*(?:,\s|,?$)", value[:8000]
    ):
        size = float(match_[2] or 1)
        if size > width:
            best, width = match_[1].rstrip(","), size
    return best


# A value that is a number: "192.26", "+1.2%", "₹2,945.60", "52.3M"
_NUMERIC = re.compile(r"^[^\w]{0,4}\d[\d.,\s]*[^\W\d_]{0,9}[^\w]{0,3}$")


class FactReader:
    """Collects the facts of one block. Recursion is bounded by the depth limit of the visible tree."""

    def __init__(self, profile: SchemaProfile, *, limit: int = 400, skip: set[int] | None = None):
        self.profile = profile
        self.limit = limit
        self.skip = skip or set()  # ids of nodes to leave out
        self.facts: list[Fact] = []
        self._label_lists: dict[tuple[Node, str], bool] = {}

    def read(self, root: Node) -> list[Fact]:
        self.facts = []
        self._visit(root, "", (), 0, root=True)
        return self.facts

    def _add(self, key: str, text: str, node: Node, **more: object) -> None:
        if text and len(self.facts) < self.limit:
            self.facts.append(Fact(key, text, node, order=len(self.facts), **more))  # type: ignore[arg-type]

    def _visit(
        self, node: Node, key: str, inherited: tuple[Hint, ...], heading: int, *, root: bool = False
    ) -> None:
        if (
            len(self.facts) >= self.limit
            or id(node) in self.skip
            or (node.region == CHROME and not root)
            or (
                node.tag == "pre" and not root
            )  # code: `author = "..."` in a listing says nothing about the page
            or (node.tag == "form" and not root and node.size < 1500)
        ):
            if node.tag == "form":
                self._form(node, key)
            return
        own = () if root else hints_of(node)
        hints = own + inherited
        heading = HEADINGS.get(node.tag, heading)
        self._attributes(node, key, hints, root)
        text_parts = [
            part
            for part in node.parts
            if (part.size if isinstance(part, Node) else any(c.isalnum() or c in _CURRENCY for c in part))
        ]
        if not text_parts:
            for child_key, child in _keyed(node, key):
                self._visit(child, child_key, (), 0)
            return
        icon = next((word for part in node.parts if isinstance(part, Node) and (word := icon_word(part))), "")
        if len(text_parts) == 1:
            if icon:
                hints = (*hints, (icon, 0.75))
            if isinstance(text_parts[0], str):
                self._text(key, clean(text_parts[0], MAX_FACT_TEXT), node, hints, heading)
            for child_key, child in _keyed(node, key):
                only = child is text_parts[0]
                self._visit(child, child_key, hints if only else (), heading if only else 0)
            return
        if _is_phrase(node, text_parts, heading):  # "Senior <em>Python</em> Developer" is one text
            self._text(key, node.text(1000), node, hints, heading)
            return
        labels = self._pairs(node, key, text_parts)
        self._headed(text_parts)
        if (
            not root
            and node.size <= MAX_FACT_TEXT
            and (own or heading or (node.size <= 200 and all(c.inline for c in node.children)))
        ):
            text = node.text(1000) if node.size <= 300 else node.block_text(MAX_FACT_TEXT)
            self._add(key, text, node, hints=hints, heading=heading, composite=True)
        weak = tuple((name, weight * 0.6) for name, weight in own)
        run = 0
        pending = ""
        first = True
        for child_key, part in _keyed_parts(node, key):
            if isinstance(part, str):
                text = clean(part, MAX_FACT_TEXT)
                if any(c.isalnum() for c in text) and id(part) not in labels:
                    given = ((pending, 0.75),) if pending else weak if first else ()
                    self._text(f"{key}/t{run}", text, node, given, heading, bare=True)
                    first, pending = False, ""
                run += 1
                continue
            if word := icon_word(part):
                pending = word
            if id(part) in labels:
                continue
            given = ((pending, 0.75),) if pending and part.size else weak if first and part.size else ()
            self._visit(part, child_key, given, heading)
            if part.size:
                first, pending = False, ""

    def _headed(self, parts: list[str | Node]) -> None:
        """A small box with a heading and one value: "License" above "MIT"."""
        if len(parts) != 2 or not all(isinstance(part, Node) for part in parts):
            return
        head, body = parts
        tag = _inner_heading(head)  # type: ignore[arg-type]
        if not tag or tag == "h1" or body.size > 200:  # type: ignore[union-attr]
            return
        label = head.text(60)  # type: ignore[union-attr]
        value = body.block_text(300).split("\n")[0].strip()  # type: ignore[union-attr]
        core = core_words(tokens(label))
        if value and (len(core) == 1 or any(core == fp.core for fp in self.profile.fields)):
            self._add(f"label:{' '.join(tokens(label))}", value, body, label=label)  # type: ignore[arg-type]

    def _text(
        self, key: str, text: str, node: Node, hints: tuple[Hint, ...], heading: int, *, bare: bool = False
    ) -> None:
        if (
            text.endswith(("...", "…"))
            and (full := clean(node.get("title"), 500)).startswith(text.rstrip(".… ")[:40])
            and len(full) > len(text) - 3
        ):
            text = full  # the visible text was cut off
        label = "" if bare else next((node.get(name)[:60] for name in _LABEL_ATTRS if node.get(name)), "")
        self._add(key, text, node, hints=hints, heading=heading, label=label)
        if len(text) > 400:
            return
        if pair := split_label(text):
            self._add(f"label:{' '.join(tokens(pair[0]))}", pair[1], node, label=pair[0])
        if len(text) <= 240 and not values.is_money(text):
            parts = [part for part in SEPARATORS.split(text) if part and any(c.isalnum() for c in part)]
            if 2 <= len(parts) <= 7:
                for index, part in enumerate(parts):
                    pair = split_label(part)
                    if pair:
                        self._add(
                            f"label:{' '.join(tokens(pair[0]))}", pair[1], node, label=pair[0], segment=True
                        )
                    else:
                        self._add(
                            f"{key}#{index}",
                            part.strip(),
                            node,
                            segment=True,
                            heading=heading if index == 0 else 0,
                        )

    def _attributes(self, node: Node, key: str, hints: tuple[Hint, ...], root: bool) -> None:
        tag, attrib = node.tag, node.el.attrib
        if tag == "a":
            href = node.get("href").strip()
            lowered = href[:7].lower()
            if lowered == "mailto:":
                self._add(f"{key}@mailto", href[7:].split("?")[0], node, attr="mailto", hints=hints)
            elif lowered[:4] == "tel:":
                self._add(f"{key}@tel", href[4:], node, attr="tel", hints=hints)
            elif href and not href.startswith("#"):
                self._add(
                    f"{key}@href",
                    href,
                    node,
                    attr="href",
                    hints=hints,
                    link_text=node.text(200) or clean(node.get("aria-label") or node.get("title"), 200),
                )
        elif tag == "img":
            self._add(
                f"{key}@src",
                image_source(node),
                node,
                attr="src",
                hints=(*hints, (node.get("alt")[:60], 0.3)),
            )
        elif tag == "time" and node.get("datetime"):
            self._add(f"{key}@datetime", clean(node.get("datetime"), 60), node, attr="datetime", hints=hints)
        elif tag in ("meta", "link", "data"):
            value = node.get("content") or node.get("href") or node.get("value")
            self._add(f"{key}@content", clean(value, 2000), node, attr="content", hints=hints)
        elif tag == "button" and (href := node.get("data-href") or node.get("data-url")):
            self._add(f"{key}@href", href, node, attr="href", hints=hints, link_text=node.text(100))
        if len(attrib) > 1 or root:
            for name, value in attrib.items():
                if (
                    isinstance(name, str)
                    and name.startswith("data-")
                    and value
                    and len(value) <= 300
                    and not _DATA_SKIP.match(name)
                    and value[0] not in "{["
                ):
                    self._add(
                        f"{key}@{name}", clean(value, 300), node, attr="data", hints=((name[5:], 0.85),)
                    )
        if (
            not node.size
            and (spoken := node.get("aria-label") or node.get("title"))
            and tag not in ("svg", "a", "button")
        ):
            self._text(f"{key}@aria", clean(spoken, 200), node, hints, 0)
        if (stars := values.rating_from_class(node.klass)) is not None:
            self._add(f"{key}@rating", f"{stars:g}", node, attr="rating", hints=(("rating", 0.9),))

    def _form(self, node: Node, key: str) -> None:
        """Forms are controls, not content, but "Apply" is often one."""
        text, action = node.text(80), node.get("action")
        if (action and node.get("method").lower() != "get") or re.search(r"\bapply\b", text, re.I):
            self._add(f"{key}@href", action, node, attr="href", link_text=text)

    def _pairs(self, node: Node, key: str, text_parts: list[str | Node]) -> set[int]:
        """Find labels among siblings and attach what follows them. Returns the ids of the label parts."""
        labels: set[int] = set()
        label, level, collected = "", 9, []  # type: ignore[var-annotated]
        cells = len(text_parts) == 2 and (node.tag == "tr" or self._in_label_list(node))
        for index, part in enumerate(text_parts):
            following = text_parts[index + 1] if index + 1 < len(text_parts) else None
            rank = HEADINGS.get(_inner_heading(part), 9) if isinstance(part, Node) else 9
            text = self._label_text(part, following, cells and index == 0) if following is not None else ""
            if text:
                self._pair(label, collected)
                label, level, collected = text, rank, []
                labels.add(id(part))
            elif label:
                if rank <= level and rank != 9:
                    self._pair(label, collected)
                    label, collected = "", []
                else:
                    collected.append(part)
        self._pair(label, collected)
        return labels

    def _label_text(self, part: str | Node, following: str | Node, first_cell: bool) -> str:
        if isinstance(part, str):
            text = clean(part, 60)
            return text.rstrip(":： ") if len(text) <= 42 and text.endswith((":", "：")) else ""
        if (
            part.size > 45
            or part.tag in ("a", "button")
            or (isinstance(following, Node) and following.size <= 45 and following.tag == part.tag == "dt")
        ):
            return ""
        text = part.text(60)
        bare = text.rstrip(":： ")
        if not bare or not any(c.isalpha() for c in bare):
            return ""
        if text.endswith((":", "：")) or part.tag in ("dt", "th") or first_cell:
            return bare
        if _LABEL_CLASS.search(part.klass) and len(bare.split()) <= 5:
            return bare
        if (
            bare.lower() in _VALUES_NOT_LABELS
            or not is_known_label(self.profile, bare)
            or self._names_value(part)
        ):
            return ""
        # "Remote" or "Berlin Office" beside other short values is a value. A label looks different from what follows it.
        if (
            isinstance(following, Node)
            and following.tag == part.tag
            and following.klass == part.klass
            and part.tag not in HEADINGS
            and not (_NUMERIC.match(following.text(60)) and not any(c.isdigit() for c in bare[:1]))
        ):
            return ""
        return bare

    def _in_label_list(self, node: Node) -> bool:
        """One row of a list of names and values, like the key statistics on a quote page. Most of the names have to be known."""
        if node.parent is None or len(node.children) != 2:
            return False
        key = (node.parent, node.tag)
        if key not in self._label_lists:
            rows = [
                child
                for child in node.parent.children[:60]
                if child.tag == node.tag and len([part for part in child.children if part.size]) == 2
            ]
            known = sum(
                1 for row in rows if is_known_label(self.profile, row.children[0].text(60).rstrip(":： "))
            )
            self._label_lists[key] = len(rows) >= 3 and known >= max(2, len(rows) * 0.4)
        return self._label_lists[key]

    def _names_value(self, part: Node) -> bool:
        """The class already says what the text is, as in <span class="location">Remote</span>, so it is no label."""
        while part is not None:
            for name, _ in hints_of(part):
                concept = identify(tokens(name), self.profile.family, True).concept
                if concept and concept != "title":
                    return True
            inner = [child for child in part.children if child.size]
            if len(inner) != 1:
                return False
            part = inner[0]
        return False

    def _pair(self, label: str, collected: list[str | Node]) -> None:
        if not label or not collected:
            return
        inline = all(isinstance(part, str) or part.inline for part in collected)
        if (
            inline and len(collected) > 1
        ):  # "<b>Location:</b> Berlin <span>map</span>": the first run is the value
            joined = clean(
                " ".join(part if isinstance(part, str) else part.text(500) for part in collected), 1000
            )
        elif len(collected) == 1:
            part = collected[0]
            joined = (
                clean(part, 2000)
                if isinstance(part, str)
                else (part.text(2000) if part.size <= 200 else part.block_text(MAX_FACT_TEXT))
            )
        else:
            joined = "\n".join(
                part.strip() if isinstance(part, str) else part.block_text(MAX_FACT_TEXT)
                for part in collected
            )[:MAX_FACT_TEXT]
        nodes = [part for part in collected if isinstance(part, Node)]
        anchor = nodes[0] if nodes else None
        name = f"label:{' '.join(tokens(label))}"
        if anchor is None:
            anchor = self.facts[-1].node if self.facts else None
        if anchor is None:
            anchor = _LOOSE
        self._add(name, joined, anchor, label=label, composite=len(collected) > 1)
        for owner in nodes[:2]:
            for inner in _some(owner, 40):
                if inner.tag == "a" and inner.get("href") and not inner.get("href").startswith("#"):
                    href = inner.get("href").strip()
                    kind = (
                        "mailto"
                        if href.lower().startswith("mailto:")
                        else "tel"
                        if href.lower().startswith("tel:")
                        else "href"
                    )
                    self._add(
                        f"{name}@{kind}",
                        href.split(":", 1)[1].split("?")[0] if kind != "href" else href,
                        inner,
                        attr=kind,
                        label=label,
                        link_text=inner.text(200),
                    )
                    return
                if inner.tag == "time" and inner.get("datetime"):
                    self._add(
                        f"{name}@datetime",
                        clean(inner.get("datetime"), 60),
                        inner,
                        attr="datetime",
                        label=label,
                    )
                    return


class _Empty:
    attrib: dict[str, str] = {}

    @staticmethod
    def get(_name: str) -> None:
        return None


_LOOSE = Node(_Empty(), "span", None, 0, 0)


_EMPHASIS = frozenset(
    ["em", "i", "mark", "sup", "sub", "wbr", "u", "font", "code", "q", "kbd", "var", "abbr"]
)


def _is_phrase(node: Node, parts: list[str | Node], heading: int) -> bool:
    if node.size > 1500 or not any(isinstance(part, str) for part in parts):
        return False
    allowed = _EMPHASIS | {"b", "strong"} if heading else _EMPHASIS
    return all(
        isinstance(part, str) or (part.tag in allowed and not part.klass) for part in parts
    ) and not any(isinstance(part, Node) and part.tag == "br" for part in node.parts)


def _inner_heading(node: Node) -> str:
    """Tag of the heading a small wrapper holds."""
    for _ in range(3):
        if node.tag in HEADINGS:
            return node.tag
        children = [child for child in node.children if child.size]
        if len(children) != 1 or children[0].size < node.size:
            return ""
        node = children[0]
    return ""


def _some(node: Node, limit: int) -> Iterator[Node]:
    for index, inner in enumerate(node.walk()):
        if index >= limit:
            return
        yield inner


def signature(node: Node) -> str:
    classes = node.classes
    return f"{node.tag}.{'.'.join(classes[:4])}" if classes else node.tag


def _keyed_parts(node: Node, key: str) -> Iterator[tuple[str, str | Node]]:
    seen: dict[str, int] = {}
    for part in node.parts:
        if isinstance(part, str):
            yield "", part
            continue
        sign = signature(part)
        count = seen[sign] = seen.get(sign, -1) + 1
        yield f"{key}/{sign}[{count}]", part


def _keyed(node: Node, key: str) -> Iterator[tuple[str, Node]]:
    for child_key, part in _keyed_parts(node, key):
        if isinstance(part, Node):
            yield child_key, part


def evidence(profile: SchemaProfile, fp: FieldProfile, fact: Fact) -> float:
    """How clearly the page itself says that this fact is the field, 0 to 1."""
    best = 0.0
    if fact.label:
        best = match(fp, identify(tokens(fact.label), profile.family))
    for name, weight in fact.hints:
        if weight > best:
            words = tokens(name)
            if fp.concept == "sku" and not families_match(family_of_words(words), profile.family):
                continue  # data-job-id isn't a product number
            if words:
                best = max(best, weight * match(fp, identify(words, profile.family, True)))
    return best
