"""A light, visible-only copy of a page's tree that the heuristics walk.

lxml proxies are slow to visit again and again, so each page is copied once into plain Python nodes. Scripts, hidden
elements and form controls are left out, and every node knows how much text it holds and which part of the page it is in.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator
from contextlib import suppress
from typing import Any

from lxml import html as lxml_html
from lxml.etree import LxmlError

from omniscrape.contracts import PageDocument
from omniscrape.extraction.direction import mark_falls
from omniscrape.extraction.text import clean, clean_block, tokens

CONTENT, SIDE, CHROME = 0, 1, 2  # main content; sidebars; navigation, footers, related lists

MAX_NODES = 120_000
_MAX_DEPTH = 180
_LXML_DEPTH = 240  # libxml2 stops at 255 levels; a page that reaches it is hostile or broken

_SKIP = frozenset(
    [
        "script",
        "style",
        "noscript",
        "template",
        "head",
        "select",
        "textarea",
        "option",
        "datalist",
        "iframe",
        "object",
        "embed",
        "canvas",
        "map",
        "param",
        "dialog",
        "video",
        "audio",
    ]
)
INLINE = frozenset(
    [
        "a",
        "abbr",
        "b",
        "bdi",
        "bdo",
        "br",
        "cite",
        "code",
        "data",
        "del",
        "dfn",
        "em",
        "font",
        "i",
        "img",
        "ins",
        "kbd",
        "label",
        "mark",
        "q",
        "s",
        "samp",
        "small",
        "span",
        "strike",
        "strong",
        "sub",
        "sup",
        "time",
        "tt",
        "u",
        "var",
        "wbr",
        "picture",
        "svg",
        "button",
    ]
)
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)

# Words in a class, id or role that mark page furniture rather than content.
_CHROME_WORDS = frozenset(
    [
        "nav",
        "navbar",
        "navigation",
        "menu",
        "submenu",
        "megamenu",
        "footer",
        "breadcrumb",
        "breadcrumbs",
        "pagination",
        "pager",
        "paginator",
        "cookie",
        "cookies",
        "consent",
        "gdpr",
        "newsletter",
        "related",
        "similar",
        "recommended",
        "recommendation",
        "recommendations",
        "upsell",
        "crosssell",
        "suggestions",
        "suggested",
        "language",
        "languages",
        "lang",
        "locale",
        "share",
        "sharing",
        "social",
        "facet",
        "facets",
        "filters",
        "filter",
        "tagcloud",
        "toc",
        "skip",
        "sitemap",
        "banner",
        "advert",
        "advertisement",
        "ads",
        "sponsor",
    ]
)
_CHROME_PAIRS = frozenset(
    {
        ("also", "bought"),
        ("also", "like"),
        ("also", "viewed"),
        ("cross", "sell"),
        ("up", "sell"),
        ("recently", "viewed"),
        ("tag", "cloud"),
        ("you", "may"),
        ("more", "from"),
        ("other", "job"),
        ("more", "job"),
    }
)
_SIDE_WORDS = frozenset(["sidebar", "aside", "widget", "rail", "complementary"])
_CHROME_ROLES = frozenset(
    [
        "navigation",
        "contentinfo",
        "banner",
        "search",
        "menu",
        "menubar",
        "tablist",
        "toolbar",
        "dialog",
        "alertdialog",
    ]
)
_RELATED_HEADING = re.compile(
    r"^\W*(?:related|similar|recommended|you (?:may|might)|people also|customers (?:also|who)|recently viewed|more (?:jobs|products|articles|stories|posts|news|from|like|in)|other (?:jobs|products|openings|articles)|"
    r"read (?:next|more)|further reading|see also|ähnliche|weitere|articles similaires|productos relacionados)\b",
    re.I,
)
_STOP_CLASS = re.compile(
    r"\d|^(?:is|has|js)-|^(?:active|featured|odd|even|first|last|highlight(?:ed)?|promoted|sponsored|selected|new|hot|sale|current|open|closed|visited|hover|focus)$"
)
_UTILITY = re.compile(
    r"^(?:[a-z0-9]+:)+|^-?(?:text|font|bg|border|rounded|shadow|flex|grid|gap|space|items|justify|content|self|order|col|row|p[xytblrse]?|m[xytblrse]?|w|h|size|min|max|leading|tracking|"
    r"z|top|left|right|bottom|inset|overflow|object|opacity|transition|duration|ease|cursor|d|align|float|position|display|line|whitespace|break|truncate|ring|fill|stroke|css|sc|jsx|emotion)-(?:\S+)$"
)


_NEVER_CHROME = frozenset(
    ["body", "main", "article", "a", "td", "th", "tr", "tbody", "span", "p", "li", "time", "dl", "dd", "dt"]
)
_MENU = re.compile(r"menu|filter|tag", re.I)


_HEAD_TAGS = frozenset(["title", "meta", "link", "script", "style", "base", "noscript", "template"])
_BODY = re.compile(r"<body[\s>]", re.I)


class Node:
    """One visible element. `parts` holds its text runs and child nodes in document order."""

    __slots__ = (
        "depth",
        "el",
        "holds_main",
        "id",
        "klass",
        "linked",
        "parent",
        "parts",
        "region",
        "size",
        "tag",
    )

    def __init__(self, el: Any, tag: str, parent: Node | None, region: int, depth: int):
        self.el, self.tag, self.parent, self.region, self.depth = el, tag, parent, region, depth
        self.parts: list[str | Node] = []
        self.klass: str = el.get("class") or ""
        self.id: str = el.get("id") or ""
        self.size = 0  # characters of visible text inside
        self.linked = 0  # of those, how many are inside links
        self.holds_main = False  # contains <main> or <h1>

    def get(self, name: str) -> str:
        return self.el.get(name) or ""

    @property
    def children(self) -> list[Node]:
        return [part for part in self.parts if isinstance(part, Node)]

    @property
    def inline(self) -> bool:
        return self.tag in INLINE

    def walk(self) -> Iterator[Node]:
        """This node and everything below it, in document order."""
        stack = [self]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node.children))

    def ancestors(self) -> Iterator[Node]:
        node = self.parent
        while node is not None:
            yield node
            node = node.parent

    def within(self, other: Node) -> bool:
        node: Node | None = self
        while node is not None and node.depth >= other.depth:
            if node is other:
                return True
            node = node.parent
        return False

    def _collect(self, out: list[str], budget: list[int]) -> None:
        block = not self.inline
        if self.tag == "br" or block:
            out.append("\n")
        for part in self.parts:
            if budget[0] <= 0:
                return
            if isinstance(part, str):
                out.append(part)
                budget[0] -= len(part)
            else:
                part._collect(out, budget)
        if self.tag in ("td", "th"):
            out.append("\t")
        elif block:
            out.append("\n")

    def text(self, limit: int = 2000) -> str:
        """Visible text on one line."""
        out: list[str] = []
        self._collect(out, [limit * 2])
        return clean("".join(out), limit)

    def block_text(self, limit: int = 20_000) -> str:
        """Visible text with line breaks between blocks and dashes before list items."""
        out: list[str] = []
        self._collect(out, [limit * 2])
        return clean_block("".join(out).replace("\t", " "), limit)

    @property
    def classes(self) -> tuple[str, ...]:
        """Class names that say what something is: no state, layout or generated names."""
        return stable_classes(self.klass)

    def __repr__(self) -> str:
        return f"<{self.tag}.{self.klass} {self.size}>"


_HASH_SUFFIX = re.compile(r"(?:-sc-[\w-]{4,24}|(?:__|--|_|-)(?=[A-Za-z]{0,9}\d)[A-Za-z0-9]{4,10})$")


def class_names(raw: str) -> list[str]:
    """Meaningful class names. CSS module names lose their hash: "JobCard_title__3xYz1" -> "JobCard_title"."""
    return [_HASH_SUFFIX.sub("", name) for name in raw[:600].split() if not _UTILITY.match(name)]


_class_cache: dict[str, tuple[str, ...]] = {}


def stable_classes(raw: str) -> tuple[str, ...]:
    found = _class_cache.get(raw)
    if found is None:
        names = [name for name in class_names(raw) if not _STOP_CLASS.search(name)]
        found = tuple(sorted(set(names)))
        if len(_class_cache) > 20_000:
            _class_cache.clear()
        _class_cache[raw] = found
    return found


class Dom:
    """The visible tree of one page."""

    def __init__(self, tree: Any):
        body = tree.find("body") if tree.tag != "body" else tree
        self.nodes = 0
        self.truncated = False
        self.root = self._build(body if body is not None else tree)
        self._mark_regions()
        self._mark_related()

    def _build(self, body: Any) -> Node:
        root = Node(body, body.tag if isinstance(body.tag, str) else "div", None, CONTENT, 0)
        if body.text:
            root.parts.append(body.text)
        # Each frame is a node and its remaining children. An explicit stack keeps hostile nesting away from the recursion limit.
        stack: list[tuple[Node, Iterator[Any]]] = [(root, iter(body))]
        while stack:
            node, children = stack[-1]
            child = next(children, None)
            if child is None:
                stack.pop()
                self._measure(node)
                continue
            tag = child.tag
            if self.nodes >= MAX_NODES:
                self.truncated = True
            elif isinstance(tag, str) and len(stack) < _MAX_DEPTH and not self.hidden(child, tag):
                self.nodes += 1
                fresh = Node(child, tag, node, CONTENT, node.depth + 1)
                node.parts.append(fresh)
                if not self._icon(child, fresh):
                    if child.text:
                        fresh.parts.append(child.text)
                    if len(child):
                        stack.append((fresh, iter(child)))
                    else:
                        self._measure(fresh)
            if child.tail:
                node.parts.append(child.tail)
        return root

    @staticmethod
    def _measure(node: Node) -> None:
        size = linked = 0
        holds_main = node.tag in ("h1", "main")
        for part in node.parts:
            if isinstance(part, str):
                size += len(part.strip())
            else:
                size += part.size
                linked += part.linked
                holds_main = holds_main or part.holds_main
        node.size, node.linked, node.holds_main = size, size if node.tag == "a" else linked, holds_main

    @staticmethod
    def hidden(el: Any, tag: str) -> bool:
        if tag in _SKIP or (tag == "input" and (el.get("type") or "").lower() == "hidden"):
            return True
        attrib = el.attrib
        if "hidden" in attrib and attrib["hidden"] != "until-found":
            return True
        style = attrib.get("style")
        return bool(style and HIDDEN_STYLE.search(style))

    @staticmethod
    def _icon(el: Any, node: Node) -> bool:
        """Icons hold no text of their own, but their name says what the text beside them is."""
        hidden = el.get("aria-hidden") == "true" and len(el) <= 2 and len(el.text or "") < 40
        if node.tag != "svg" and not hidden and "material-" not in node.klass:
            return False
        extra = [
            el.get("aria-label"),
            el.get("title"),
            el.get("data-icon"),
            el.text if node.tag != "svg" else None,
        ]
        if node.tag == "svg":
            for child in list(el)[:4]:
                if isinstance(child.tag, str):
                    extra.append(
                        child.text if child.tag == "title" else child.get("href") or child.get("xlink:href")
                    )
        node.klass = " ".join([node.klass, *(word[:60] for word in extra if word)]).strip()
        return True

    def _mark_regions(self) -> None:
        total = self.root.size or 1
        stack: list[tuple[Node, int]] = [(self.root, CONTENT)]
        while stack:
            node, inherited = stack.pop()
            node.region = region = (
                inherited if inherited == CHROME else max(inherited, self._region(node, total))
            )
            stack.extend((child, region) for child in node.children)

    @staticmethod
    def _region(node: Node, total: int) -> int:
        tag = node.tag
        if tag in ("nav", "footer", "menu"):
            return CHROME
        role = node.el.get("role")
        if role and role.lower() in _CHROME_ROLES and not node.holds_main:
            return CHROME
        region = SIDE if tag == "aside" else CONTENT
        if (
            node.holds_main or tag in _NEVER_CHROME or tag in HEADINGS
        ):  # "has-sidebar" and "job-header" wrap the content itself
            return region
        if tag == "header":
            return (
                region
                if any(up.tag in ("article", "main", "li", "section") for up in node.ancestors())
                else CHROME
            )
        if not node.klass and not node.id:
            return region
        named = _named_region(f"{node.klass} {node.id}")
        if named == CHROME:
            density = node.linked / (node.size or 1)
            if density < 0.5 and (
                node.size > total * 0.5 or _MENU.search(node.klass)
            ):  # a restaurant's menu, a page-wide "filters" wrapper
                return region
        return max(region, named)

    def _mark_related(self) -> None:
        """Lists under a "Related jobs" heading are not what the page is about."""
        for node in list(self.root.walk()):
            if (
                node.tag not in HEADINGS
                or node.region == CHROME
                or node.size > 60
                or not _RELATED_HEADING.match(node.text(60))
            ):
                continue
            anchor = node
            while (
                anchor.parent is not None
                and anchor.parent.size <= node.size + 20
                and anchor.parent.tag not in ("body", "main")
            ):
                anchor = anchor.parent  # the heading sits in a small header element of its own
            if anchor.parent is None:
                continue
            siblings = anchor.parent.children
            level = HEADINGS[node.tag]
            for sibling in siblings[siblings.index(anchor) :]:
                if sibling is not anchor and HEADINGS.get(sibling.tag, 9) <= level:
                    break
                set_region(sibling, CHROME)


def set_region(node: Node, region: int) -> None:
    for inner in node.walk():
        inner.region = max(inner.region, region)


_region_cache: dict[str, int] = {}


def _named_region(names: str) -> int:
    found = _region_cache.get(names)
    if found is not None:
        return found
    found = CONTENT
    for name in names[:400].split():
        if _UTILITY.match(name):
            continue
        words = [word.lower() for word in tokens(name)]
        raw = {word.lower() for word in re.split(r"[^A-Za-z]+", name)} | set(words)
        if any(pair in _CHROME_PAIRS for pair in itertools.pairwise(words)) or (
            raw & _CHROME_WORDS and not raw & {"has", "with", "no", "content", "main", "result"}
        ):
            found = CHROME
        elif raw & _SIDE_WORDS and not raw & {"has", "with", "no", "content", "main"}:
            found = max(found, SIDE)
    if len(_region_cache) > 20_000:
        _region_cache.clear()
    _region_cache[names] = found
    return found


def prepare(doc: PageDocument) -> PageDocument:
    """Make `doc.tree` and `doc.fast` safe to use on any input. Every public function calls this first.

    lxml refuses documents without elements and, when a page leaves out its <body> tag, files HTML5 elements such as
    <header> and <main> under <head>. Selectolax gets that right but needs quadratic time for thousands of nested tags.
    """
    if "_omni_ready" not in doc.__dict__:
        doc.__dict__["_omni_ready"] = True
        _parse(doc)
        with suppress(LxmlError, ValueError, RecursionError):
            mark_falls(doc.tree, doc.html)
    return doc


def _parse(doc: PageDocument) -> None:
    try:
        tree = doc.tree
    except (LxmlError, ValueError, TypeError, AssertionError):
        tree = lxml_html.document_fromstring(b"<html><body></body></html>", base_url=doc.url)
        doc.__dict__["tree"] = tree
        with suppress(Exception):
            doc.__dict__["fast"] = _parse_fast("<html><body></body></html>")
        return
    if len(doc.html) > 5_000 and _too_deep(tree):
        doc.__dict__["fast"] = _parse_fast(lxml_html.tostring(tree, encoding="unicode"))
        return
    head = tree.find("head")
    if (head is not None and any(child.tag not in _HEAD_TAGS for child in head)) or not _BODY.search(
        doc.html
    ):
        source = (doc.fast.html or "").encode("utf-8", errors="replace")
        with suppress(LxmlError, ValueError, AssertionError):
            parser = lxml_html.HTMLParser(encoding="utf-8", remove_comments=True, huge_tree=False)
            doc.__dict__["tree"] = lxml_html.document_fromstring(source, parser=parser, base_url=doc.url)


def _parse_fast(source: str) -> Any:
    from selectolax.lexbor import LexborHTMLParser

    return LexborHTMLParser(source)


def _too_deep(tree: Any) -> bool:
    return bool(tree.getroottree().xpath("boolean(" + "/*" * _LXML_DEPTH + ")"))


def dom_of(doc: PageDocument) -> Dom:
    """The visible tree of a page, built once and kept on the document."""
    prepare(doc)
    found = doc.__dict__.get("_omni_dom")
    if found is None:
        found = doc.__dict__["_omni_dom"] = Dom(doc.tree)
    return found
