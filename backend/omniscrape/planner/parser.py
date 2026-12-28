"""Reads an English scraping request without a model.

The parser peels a request apart in layers. Addresses, file formats, scope phrases ("on this website"), filters ("only in
Berlin") and exclusions ("except the images") are recognized and taken out first. What is left is short and has one of a few
shapes: "RECORDS with FIELDS", "FIELDS of every RECORD", "for each RECORD: FIELDS", or a plain list. The vocabulary settles
what is a record and what is a field, and unknown nouns are accepted in the positions where a noun is expected.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Literal
from urllib.parse import urlsplit

from omniscrape.contracts import DataType
from omniscrape.enums import FieldType
from omniscrape.planner import grammar as g
from omniscrape.planner.text import (
    Clause,
    fix_spelling,
    name_market_terms,
    normalize,
    sentences,
    split_clauses,
)
from omniscrape.planner.vocabulary import (
    ALIASES,
    BOOLEAN_WORDS,
    ENTITY_BY_NAME,
    FIELD_GROUPS,
    FILLER_ADJECTIVES,
    GENERIC_NOUNS,
    KEEP_PLURAL,
    LIST_WORDS,
    NAME_WORDS,
    infer_type,
    plural,
    singular,
    slug,
)

FilterKind = Literal["place", "money", "date", "topic", "limit", "sort", "section", "other"]


@dataclass(slots=True)
class Wanted:
    """A field someone asked for."""

    name: str
    type: FieldType
    required: bool = False
    optional: bool = False
    description: str = ""


@dataclass(slots=True)
class Filter:
    """A condition the crawler can't apply by itself."""

    kind: FilterKind
    text: str


@dataclass
class Request:
    entity: str | None = None  # known or new, snake_case singular
    fields: list[Wanted] = field(default_factory=list)
    kinds: list[DataType] = field(default_factory=list)
    kind_fields: list[Wanted] = field(default_factory=list)  # fields asked of images, documents or tables
    kind_word: str = ""  # "video" when the fields are about videos
    topics: list[str] = field(default_factory=list)  # "software engineering"
    filters: list[Filter] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)  # sections and paths that were mentioned
    hosts: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    other_entities: list[str] = field(default_factory=list)
    output_format: str | None = None
    everything: bool = False
    needs_browser: bool = False

    @property
    def understood(self) -> bool:
        return bool(self.entity or self.fields or self.kinds or self.everything)


@dataclass(slots=True)
class Noun:
    """What a noun phrase stands for."""

    entity: str | None = None
    kind: DataType | None = None
    topics: list[str] = field(default_factory=list)
    known: bool = False
    generic: bool = False
    source: DataType | None = None  # "products from the JSON API"
    word: str = ""  # which kind of content: "video"


@dataclass(slots=True)
class _Item:
    """One entry of a plain list, read both ways."""

    raw: str
    noun: Noun
    wanted: Wanted | None

    @property
    def quantified(self) -> bool:
        return bool(re.match(r"^\s*(?:all|every|each|list of)\b", self.raw, re.I))

    @property
    def plural(self) -> bool:
        return _is_plural(self.raw)


def resolve_noun(phrase: str) -> Noun:
    """ "all open software engineering positions" -> job_opening, topic "software engineering" """
    phrase = g.LIST_OF.sub("", phrase.strip(" .,:;()\"'"))
    head, *rest = re.split(r"\s+(?:of|for|from|in|on|at|about|by|to|per)\s+", phrase, maxsplit=1)
    words = [w for w in re.findall(r"[\w&+#./'-]+", head.lower().replace("'s ", " ")) if w != "&"]
    while words and words[0] in FILLER_ADJECTIVES and " ".join(singular(w) for w in words) not in g.PHRASES:
        words.pop(0)
    after = (
        [
            w
            for w in re.findall(r"[\w+#-]+", rest[0].lower())
            if w not in FILLER_ADJECTIVES and singular(w) not in GENERIC_NOUNS
        ]
        if rest
        else []
    )
    source = g.PHRASES.get(" ".join(singular(w) for w in after))
    while words and (words[-1] in FILLER_ADJECTIVES or words[-1] in g.PARTICIPLES):
        words.pop()
    while words:
        for size in range(min(g.LONGEST_PHRASE, len(words)), 0, -1):
            key = " ".join(singular(w) for w in words[-size:])
            if hit := g.PHRASES.get(key) or g.PHRASES.get(" ".join(words[-size:])):
                from_kind = bool(source and source[0] == "kind" and hit[0] == "entity")
                topics = _topic(words[:-size]) + ([] if from_kind else _topic(after))
                if (
                    hit[1] == "listing"
                    and words[:-size]
                    and (closer := resolve_noun(" ".join(words[:-size]))).known
                ):
                    return closer  # "event listings" are events
                if hit[1] == "item" and _topic(words[:-size]):  # "graphics cards" are not just cards
                    return Noun(entity=slug(" ".join([*words[-size - 2 : -1], singular(words[-1])])))
                if hit[1] == "link" and from_kind and source:  # "links to PDFs"
                    return Noun(kind=source[1], known=True)  # type: ignore[arg-type]
                if hit[0] == "kind":
                    return Noun(kind=hit[1], topics=topics or _kind_topic(key), known=True, word=key)  # type: ignore[arg-type]
                return Noun(
                    entity=hit[1],
                    topics=topics,
                    known=True,
                    source=source[1] if source and from_kind else None,
                )  # type: ignore[arg-type]
        if singular(words[-1]) in g.TRAILING_NOISE:
            words.pop()
            continue
        break
    words = [w for w in words if w not in FILLER_ADJECTIVES]
    if not words:
        inner = resolve_noun(rest[0]) if rest else Noun(generic=True)  # "the data in the tables"
        return inner if inner.known else Noun(generic=True)
    if len(words) > 4 or not re.search(r"[a-z]{2}", words[-1]):
        return Noun()
    return Noun(entity=slug(" ".join([*words[-3:-1], singular(words[-1])])))


def _topic(words: list[str]) -> list[str]:
    kept = [
        w
        for w in words
        if w not in FILLER_ADJECTIVES and singular(w) not in GENERIC_NOUNS and not w.isdigit()
    ]
    return [" ".join(kept)] if kept else []


def _kind_topic(phrase: str) -> list[str]:
    """Some names of a kind say what it is about, like "exchange rate" for tables."""
    return (
        [phrase]
        if phrase
        in (
            "exchange rate",
            "standings",
            "league table",
            "price list",
            "annual report",
            "whitepaper",
            "brochure",
            "datasheet",
            "manual",
        )
        else []
    )


def parse_instruction(instruction: str) -> Request:
    return _Parser().parse(instruction)


class _Parser:
    def __init__(self) -> None:
        self.request = Request()
        self._strength = 0  # how sure the record type is: 3 "for each X", 2 "X with ...", 1 mentioned
        self._loose: list[list[_Item]] = []  # plain lists, settled once the whole text is read
        self._required: list[str] = []
        self._optional: list[str] = []
        self._narration: list[
            str
        ] = []  # "We're tracking rental prices": only used when nothing else is understood

    def parse(self, instruction: str) -> Request:
        text = self._take_addresses(normalize(instruction))
        text = self._take_format(name_market_terms(fix_spelling(text)))
        if g.BROWSER.search(text):
            self.request.needs_browser = True
        for clause in split_clauses(text):
            self._clause(clause)
        if not self._loose and not self.request.understood:
            for text in self._narration:
                self._phrase(text)
        self._settle()
        return self.request

    # ------------------------------------------------------------------ layers that are taken out

    def _offer(self, match: re.Match[str]) -> str:
        """ "apartments for rent": the kind of offer helps to find pages but isn't part of the record's name."""
        self.request.hints += [match.group(1).lower(), f"for-{match.group(1).lower()}"]
        return ""

    def _take_addresses(self, text: str) -> str:
        def address(match: re.Match[str]) -> str:
            url = match.group()
            if re.fullmatch(r"schema\.org", url, re.I):
                return url
            parts = urlsplit(url if "://" in url else f"https://{url}")
            if parts.hostname:
                self.request.hosts.append(parts.hostname.lower())
            self._add_path(parts.path)
            return "this website"

        def path(match: re.Match[str]) -> str:
            if text[: match.start()].endswith(tuple("0123456789")):
                return match.group()
            self._add_path(match.group())
            return " this page"

        return g.PATH.sub(path, g.URL.sub(address, text))

    def _add_path(self, path: str) -> None:
        self.request.hints += [
            w
            for part in path.split("/")
            for w in [part.lower()]
            if re.fullmatch(r"[a-z][a-z-]{1,30}", w) and w not in ("html", "index")
        ]

    def _take_format(self, text: str) -> str:
        def found(match: re.Match[str]) -> str:
            name = match.group(1).lower()
            self.request.output_format = g.FORMATS.get(name) or g.FORMATS.get(name.rstrip("s"))
            return " "

        text = g.FORMAT_LEAD.sub(lambda m: f"{found(m)}list ", text)
        text = g.OUTPUT_FORMAT.sub(found, text)
        return text if self.request.output_format else g.LONE_FORMAT.sub(found, text, count=1)

    def _filter(self, kind: FilterKind, text: str) -> None:
        text = re.sub(r"^[\s,]*(?:(?:but|and)\s+)?", "", text).strip(" ,.;")
        text = re.sub(r"\s+(?:of|and|or|but)$", "", text)
        if text and not any(f.text.lower() == text.lower() for f in self.request.filters):
            self.request.filters.append(Filter(kind, text))

    def _take_filters(self, text: str) -> str:
        """Removes conditions the crawler can't apply and remembers them."""

        def take(kind: FilterKind):
            def replace(match: re.Match[str]) -> str:
                self._filter(kind, match.group())
                return " "

            return replace

        def limit(match: re.Match[str]) -> str:
            self._filter("limit", match.group())
            return " " if match.group("pages") or match.group("count") else " all "

        def numeric(match: re.Match[str]) -> str:
            words = match.group().lower()
            unit = (match.group("unit") or "").lower()
            money = re.search(
                r"[$€£¥]|usd|eur|gbp|dollar|euro|pound|cost|pric|salar|pay|rent|fee|\d\s?k\b|per ", words
            )
            self._filter(
                "money"
                if money
                else "date"
                if unit.startswith(("day", "week", "month", "hour"))
                else "other",
                match.group(),
            )
            return " "

        text = g.OFFERED_BY.sub(" ", text)
        text = g.SORT.sub(take("sort"), text)
        text = g.LIMIT.sub(limit, text)
        text = g.DATE_FILTER.sub(take("date"), text)
        text = g.IN_STOCK.sub(take("other"), text)
        text = g.WITH_NO.sub(take("other"), g.COUNTED.sub(take("other"), text))
        text = g.NUMERIC_FILTER.sub(numeric, text)
        text = g.BY_NAME.sub(take("other"), text)
        text = g.PLACE.sub(self._place, text)
        text = g.RELATIVE.sub(self._relative, text)
        text = g.PLACE_LOWER.sub(self._place, text)
        text = g.ONLY.sub(self._only, text)
        return g.ABOUT.sub(self._about, text)

    def _place(self, match: re.Match[str]) -> str:
        if match.groupdict().get("start"):  # "from Berlin to Rome"
            self._filter("other", match.group())
            return " "
        words = match.group("place").lower().replace(",", " ").split()
        lower_case = match.group("place")[0].islower()
        if (
            words[0] in g.NOT_PLACES
            or singular(words[-1]) in GENERIC_NOUNS
            or g.PHRASES.get(singular(words[-1]), ("",))[0] == "kind"
        ):
            return match.group()
        if lower_case:
            before = match.string[: match.start()].split()
            if not before or any(
                w in FILLER_ADJECTIVES or slug(singular(w)) in g.FIELD_SLUGS or singular(w) in g.PHRASES
                for w in words
            ):
                return match.group()
        self._filter("place", match.group())
        return " "

    def _relative(self, match: re.Match[str]) -> str:
        text = match.group().strip()
        if g.OPTIONAL.search(text) or g.MUST_HAVE.search(text):
            return match.group()
        body = re.sub(r"^.*?\b(?:have|has|contain|contains)\s+", "", text, flags=re.I)
        if (
            body != text
            and re.search(r",|\band\b", match.string[match.start() :])
            and self._looks_like_fields(body)
        ):
            return f" with {body}"  # "products that have a name, a price and a rating"
        if re.search(
            r"\b(?:is|are|was|were)\s+(?:currently\s+|publicly\s+)?(?:listed|available|shown|displayed|published|posted|visible|there|open|online|public)\s*(?:here|online|now|today)?$",
            text,
            re.I,
        ):
            return " "
        self._filter("other", text)
        return " "

    def _only(self, match: re.Match[str]) -> str:
        self._filter(
            "place" if re.search(r"\b(?:in|near|from)\s+\w+$", match.group()) else "other", match.group()
        )
        return " "

    def _about(self, match: re.Match[str]) -> str:
        """ "articles about climate change" has a topic, "information about each product" doesn't."""
        topic = match.group("topic").strip()
        before = match.string[: match.start()].strip()
        noun = resolve_noun(topic)
        if (
            not before
            or resolve_noun(before).generic
            or (noun.known and re.match(rf"{g.DETERMINER}\b", topic, re.I))
        ):
            return match.group()
        self._topics([re.sub(rf"^(?:{g.DETERMINER})\s+", "", topic, flags=re.I)])
        return " "

    def _topics(self, topics: list[str]) -> None:
        for topic in topics:
            if topic.lower() not in (t.lower() for t in self.request.topics):
                self.request.topics.append(topic)

    def _take_exclusions(self, text: str) -> str:
        def skip_incomplete(match: re.Match[str]) -> str:
            return f"every {match.group('what')} must have "

        def exclude(match: re.Match[str]) -> str:
            what = match.group("what")
            parts = [p for p in g.ITEM_SPLIT.split(what) if p.strip() and not g.FURNITURE.match(p)]
            items = [self._field(part) for part in parts]
            nouns = [resolve_noun(part) for part in parts]
            for item, noun in zip(items, nouns, strict=True):
                if noun.kind:
                    self.request.excluded.append(noun.kind)
                if item and (item.name in g.FIELD_SLUGS or noun.kind):
                    self.request.excluded.append(item.name)
                elif noun.known and noun.entity:
                    self.request.excluded.append(noun.entity)
                elif not noun.kind:
                    self._filter("other", match.group())
                    break
            return " "

        return g.EXCLUDE.sub(exclude, g.MUST_SKIP.sub(skip_incomplete, text))

    def _take_scope(self, text: str) -> str:
        def section(match: re.Match[str]) -> str:
            words = [
                w
                for w in match.group(1).lower().split()
                if w not in FILLER_ADJECTIVES and singular(w) not in GENERIC_NOUNS
            ]
            if not words:
                return " "
            place = match.group(2).lower()
            if (
                singular(words[-1]) in g.PHRASES
                and place in ("page", "pages")
                and re.match(r"\s*of\b", match.group(), re.I)
            ):
                return match.group()
            self.request.hints += [*words, "-".join(words)] if len(words) > 1 else words
            if place in ("category", "categories", "department", "aisle", "collection"):
                self._filter("section", " ".join(words))
            return " "

        text = g.PAGING.sub(" ", text)
        text = g.SITE_FOR.sub(" ", g.SECTION.sub(section, text))
        return g.SCOPE.sub(" ", g.STORE.sub(" ", g.EMPLOYER.sub(" ", text)))

    # ------------------------------------------------------------------ grammar

    def _clause(self, clause: Clause) -> None:
        if g.COURTESY.match(clause.text) and not clause.items:
            return
        text = g.COURTESY_END.sub("", clause.text)
        if ";" in text:  # "title and price; rating is optional"
            segments = text.split(";")
            text = ";".join(
                s for s in segments if not (g.FLAGGED.fullmatch(s.strip()) and self._requirements(s))
            )
        for pattern, replacement in g.QUESTIONS:
            text = pattern.sub(replacement, text)
        text = g.OFFER.sub(self._offer, g.MENTIONS.sub("all articles about ", text))
        text = self._take_exclusions(text)
        text = self._take_scope(text)
        if not clause.items and self._requirements(text):
            return
        text = self._take_filters(text)
        text = re.sub(r"\s+", " ", re.sub(r"\s+([,.;:])", r"\1", text)).strip(" ,;")
        if clause.items:
            self._bullets(text, clause.items)
            return
        for part in g.SPLIT_VERBS.split(text):
            if part and part.strip():
                self._phrase(part)

    def _requirements(self, text: str) -> bool:
        """Sentences that only say which fields are required or optional."""
        if match := g.MUST_HAVE.search(text):
            fields = self._fields(text[match.end() :])
            before = _strip_lead(text[: match.start()])
            if before and not g.FILLER_ITEM.match(before):
                noun = resolve_noun(re.sub(r"\b(?:that|which)$", "", before).strip())
                if noun.known and noun.entity:
                    self._entity(noun, 1)
            self._add_fields(fields)
            if match.group("verb").lower() != "should" or "always" in match.group().lower():
                self._required += [f.name for f in fields]
            return True
        matches = list(g.FLAGGED.finditer(text))
        if not matches or not re.search(r"[\s,.]*$", text[matches[-1].end() :]):
            return False
        if len(text) - sum(len(m.group()) for m in matches) > 12:
            return False
        for match in matches:
            names = [
                f.name
                for f in self._fields(
                    re.sub(r"^(?:and|but|while)\s+", "", match.group("names").strip(" ,"), flags=re.I)
                )
            ]
            optional = (
                match.group("flag")
                .lower()
                .startswith(("optional", "empty", "missing", "blank", "left", "nice"))
            )
            (self._optional if optional else self._required).extend(names)
        return True

    def _bullets(self, lead: str, items: list[str]) -> None:
        lead = _strip_lead(lead.rstrip(" :"))
        if lead:
            self._phrase(f"{lead}:")
        entries = [_Item(item, resolve_noun(item), None) for item in items]
        if not self.request.entity and all(self._role(entry) in ("kind", "record") for entry in entries):
            self._loose.append(entries)
        else:
            self._add_fields([wanted for item in items for wanted in self._bullet(item)])

    def _bullet(self, item: str) -> list[Wanted]:
        """A bullet is one field, optionally followed by an explanation: "Price: in euros, without shipping"."""
        match = re.match(r"^(?P<name>[^:(]{2,40}?)\s*(?::|\s[-–—]\s)\s*(?P<note>.+)$", item)
        if not match:
            return self._fields(item)
        note = match.group("note").strip()
        fields = self._fields(match.group("name"))
        kind = g.TYPE_WORDS.get(re.sub(g.OPTIONAL, "", re.sub(g.REQUIRED, "", note)).strip(" ,()").lower())
        for wanted in fields:
            wanted.optional = wanted.optional or bool(g.OPTIONAL.search(note))
            wanted.required = wanted.required or bool(g.REQUIRED.search(note))
            if kind:
                wanted.type = kind
            else:
                wanted.description = note[:200]
        return fields

    def _phrase(self, text: str) -> None:
        if story := g.NARRATION.match(text.strip()):
            self._narration.append(text.strip()[story.end() :])
            return
        polite = g.ITEM_LEAD.sub("", text.strip())
        text = polite if g.BROWSE_LEAD.match(polite) else _strip_lead(text)
        if browse := g.BROWSE_LEAD.match(text):
            rest = text[browse.end() :].strip()
            noun = resolve_noun(rest)
            if not re.search(r",|:|\b(?:with|and)\b", rest):
                if noun.known and noun.entity:
                    self._entity(noun, 1)
                self.request.everything = self.request.everything or noun.generic  # "crawl the whole site"
                return
            text = _strip_lead(rest)
        if not text.strip(" .,:") or (g.BROWSER.search(text) and g.ABOUT_SITE.match(text)):
            return
        if match := g.FOR_EACH.match(text):
            noun = resolve_noun(match.group("noun"))
            if noun.entity and not self._is_plain_field(match.group("noun")):
                self._entity(noun, 3)
                text = _strip_lead(text[match.end() :])
                self._add_fields(self._fields(text))
                return
            if noun.kind:
                self._kind(noun)
                self._add_kind_fields(self._fields(_strip_lead(text[match.end() :])))
                return
        if ":" in text and self._colon(text):
            return
        text = self._take_source(text.rstrip(" :"))
        if owner := g.POSSESSIVE.match(text):  # "every laptop's price and model"
            noun = resolve_noun(owner.group("noun"))
            if noun.known and noun.entity and not self._is_plain_field(owner.group("noun")):
                self._entity(noun, 3)
                self._add_fields(self._fields(owner.group("rest")))
                return
        if self._record_with_fields(text) or self._fields_of_record(text):
            return
        self._plain(text)

    def _take_source(self, text: str) -> str:
        """ "questions and answers from the help center": the end names a place on the site, not the records."""
        match = g.FROM_THE.search(text)
        if not match:
            return text
        noun = resolve_noun(match.group("place"))
        if noun.known or noun.generic:
            return text
        words = [
            w for w in re.findall(r"[a-z-]+", match.group("place").lower()) if w not in FILLER_ADJECTIVES
        ]
        self.request.hints += [*words, "-".join(words)] if len(words) > 1 else words
        return text[: match.start()]

    def _colon(self, text: str) -> bool:
        left, right = (part.strip() for part in text.split(":", 1))
        label = g.FIELDS_LABEL.sub("", re.sub(r"\b(?:the|following|these)\b", " ", left)).strip(" ,")
        each = re.search(
            rf"\b(?:for|of|from|about|per|on)\s+(?:{g.DETERMINER}\s+)*(?P<noun>[^,:]+)$", left, re.I
        )
        noun = (
            resolve_noun(each.group("noun")) if each else resolve_noun(label) if label else Noun(generic=True)
        )
        if each and noun.generic and label:
            noun = resolve_noun(label[: each.start()])
        if connector := g.CONNECTOR.search(left):
            noun = resolve_noun(left[: connector.start()]) if not each else noun
        fields = self._fields(right) if right else []
        if noun.kind:
            self._kind(noun)
            self._add_kind_fields(fields)
        elif (
            noun.entity
            and (noun.known or each or _is_plural(label))
            and not self._is_plain_field(label or left)
        ):
            self._entity(noun, 3 if each else 2)
            self._add_fields(fields)
        elif right:
            if fields and not noun.generic and self._is_plain_field(label):
                fields = self._fields(label) + fields
            self._add_fields(fields)
        return True

    def _record_with_fields(self, text: str) -> bool:
        """ "all products with name and price" """
        bracket = re.match(r"^(?P<left>[^(]+)\((?P<right>[^)]*(?:,|\band\b)[^)]*)\)\s*$", text)
        connector = None if bracket else g.CONNECTOR.search(text)
        if bracket:
            left, right = bracket.group("left"), bracket.group("right")
        elif connector and connector.start() > 0:
            left, right = text[: connector.start()], text[connector.end() :]
        else:
            return False
        noun = resolve_noun(left)
        if noun.kind and not re.search(r",|\band\b", left):
            self._kind(noun)
            self._add_kind_fields(self._fields(right))
            return True
        quantified = bool(re.match(r"^(?:all|every|each|any|the list|list|a list)\b", left.strip(), re.I))
        if (
            noun.generic and "," not in left and not self._is_plain_field(left)
        ):  # "a list of rows with title and url"
            if not self._fields_of_record(right):
                self._add_fields(self._fields(right))
            return True
        if not noun.known and (named := self._named_records(left)):  # "city names and their temperatures"
            self._entity(named, 2)
            self._add_fields(self._fields(left) + self._fields(right))
            return True
        items = [part for part in g.ITEM_SPLIT.split(left) if part.strip()]
        if len(items) > 1:
            first = resolve_noun(items[0])
            if not (
                first.known
                and first.entity
                and not self._is_plain_field(items[0])
                and self._is_plain_field(items[-1])
            ):
                return False
            noun, right = first, ", ".join([*items[1:], right])
        elif self._is_plain_field(left) and not quantified and not self._is_record(left):
            return False
        if inner := g.OF_RECORD.search(
            left
        ):  # "details of all products including price", "names of employees with emails"
            target = resolve_noun(inner.group("noun"))
            source = left[: inner.start()]
            if (
                target.entity
                and (target.known or re.search(r"\b(?:each|every|all|any)\b", inner.group("det"), re.I))
                and self._is_plain_field(source)
                and not self._is_record(source)
            ):
                self._entity(target, 3)
                self._add_fields(self._fields(source) + self._fields(right))
                return True
        if noun.entity:
            self._entity(noun, 2)
            for part in self._split_items(right):
                attached = resolve_noun(part)
                if attached.kind == "documents":  # "press releases with PDF attachments"
                    attached.topics = []
                    self._kind(attached)
                else:
                    self._add_fields(self._fields(part))
            return True
        return False

    def _named_records(self, text: str) -> Noun | None:
        """ "all the city names" lists cities."""
        words = re.findall(r"[a-z]+", text.lower())
        if len(words) < 2 or singular(words[-1]) not in NAME_WORDS or singular(words[-1]) == words[-1]:
            return None
        noun = resolve_noun(" ".join(words[:-1]))
        return noun if noun.entity else None

    def _fields_of_record(self, text: str) -> bool:
        """ "name, price and rating of every product" """
        candidates = [m for p in g.PREPOSITION.finditer(text) if (m := g.OF_RECORD.match(text, p.start()))]
        if not candidates:
            return False
        quantified = [m for m in candidates if re.search(r"\b(?:each|every|all|any)\b", m.group("det"), re.I)]
        match = (quantified or candidates)[0]
        name, *more = g.ITEM_SPLIT.split(match.group("noun"), maxsplit=1)
        noun, left = resolve_noun(name), text[: match.start()]
        if not match.group("det").strip() and g.MEASURE_OF.search(left):
            return False  # "number of employees" is one field
        if noun.entity and not noun.known and not quantified:
            named = (
                re.match(r"\s+(?:of|for|from)\s", match.group(), re.I) and noun.entity not in g.FIELD_SLUGS
            )
            if not named:
                return False
        if not (noun.entity or noun.kind):
            return False
        left_noun = resolve_noun(left)
        if len([p for p in g.ITEM_SPLIT.split(left) if p.strip()]) == 1:
            if (
                left_noun.generic
            ):  # "information about each product", but "full text of every article" is a field
                text_field = self._fields(left) if re.search(r"\b(?:text|content|body)$", left, re.I) else []
                self._target(noun, 2, text_field + (self._fields(more[0]) if more else []))
                return True
            if (left_noun.kind or self._is_record(left)) and not self._is_plain_field(left):
                return False  # "reviews of products" are reviews
        self._target(noun, 3, self._fields(left) + (self._fields(more[0]) if more else []))
        return True

    def _target(self, noun: Noun, strength: int, fields: Sequence[Wanted] = ()) -> None:
        if noun.kind:
            self._kind(noun)
            self._add_kind_fields(fields)
        else:
            self._entity(noun, strength)
            self._add_fields(fields)

    def _plain(self, text: str) -> None:
        """A bare noun or list. Whether its items are records or fields depends on the rest of the text."""
        if re.match(
            r"^(?:absolutely |literally |basically )?(?:everything|anything|all(?: of)?(?: it| this| that| the (?:data|content|information|info))?|(?:all |the |this |that |my |our |every |whole |entire |full |any |public |visible )*(?:data|content|contents|information|info|website|site|page|pages|web page|website content|site content|page content|useful data|useful information|useful info))$",
            text.strip(" .,"),
            re.I,
        ):
            self.request.everything = True
            return
        if g.ALL_TEXT.match(text.strip(" .,")):
            self.request.kinds.append("articles")
            return
        items = []
        for raw in [part for item in self._split_items(text) for part in self._alternatives(item)]:
            noun = resolve_noun(raw)
            if g.FILLER_ITEM.match(raw) and not noun.known and not noun.generic:
                continue
            if noun.generic and re.search(r"\b(?:everything|all|every)\b", raw, re.I):
                self.request.everything = True
            elif (wanted := self._field(raw)) or noun.kind or noun.entity:
                items.append(_Item(raw, noun, wanted))
        if items:
            self._loose.append(items)

    def _role(self, item: _Item) -> Literal["kind", "record", "field", "unknown"]:
        noun, wanted = item.noun, item.wanted
        if noun.kind:
            return "kind"
        if noun.entity in ("page", "link") and wanted:
            return "field"
        if self._is_record(item.raw):
            return "record"
        if wanted and (
            wanted.name in g.FIELD_SLUGS
            or wanted.type is not FieldType.TEXT
            or "_" in item.raw
            or wanted.name.split("_")[-1] in g.FIELD_SLUGS
        ):
            return "field"
        return "unknown" if noun.entity or wanted else "field"

    def _is_record(self, text: str) -> bool:
        """Whether a phrase names records more than a field: "all companies" yes, "company" no."""
        noun = resolve_noun(text)
        if not noun.known or not noun.entity:
            return False
        words = re.findall(r"[a-z]+", text.lower())
        if not words:
            return False
        name = slug(" ".join(w for w in words if w not in FILLER_ADJECTIVES))
        single = slug(" ".join(singular(w) for w in name.split("_")))
        if name in g.FIELD_SLUGS or single in g.FIELD_SLUGS or ALIASES.get(single) or name in FIELD_GROUPS:
            quantified = re.match(r"^\s*(?:all|every|each|list of)\b", text, re.I) is not None
            return quantified and noun.entity not in (
                "contact",
                "link",
                "page",
                "category",
                "stock",
                "country",
                "person",
                "review",
                "comment",
            )
        return True

    def _is_plain_field(self, text: str) -> bool:
        words = [
            w
            for w in re.findall(r"[a-z0-9]+", text.lower())
            if w
            not in (
                "the",
                "a",
                "an",
                "all",
                "their",
                "its",
                "every",
                "each",
                "full",
                "complete",
                "exact",
                "entire",
            )
        ]
        name = "_".join(words)
        single = "_".join([*words[:-1], singular(words[-1])]) if words else ""
        last = singular(words[-1]) if words else ""
        return bool(words) and (
            name in g.FIELD_SLUGS or single in g.FIELD_SLUGS or (last in NAME_WORDS and len(words) > 1)
        )

    def _looks_like_fields(self, text: str) -> bool:
        items = [i for i in self._split_items(text) if i.strip()]
        return bool(items) and all(self._is_plain_field(i) for i in items)

    # ------------------------------------------------------------------ field lists

    def _split_items(self, text: str) -> list[str]:
        """List items with their brackets and with "if available" kept on the item it belongs to."""
        brackets: list[str] = []

        def stash(match: re.Match[str]) -> str:
            brackets.append(match.group())
            return f"\x00{len(brackets) - 1}\x00"

        text = re.sub(r"\([^)]*\)", stash, text)
        for index, phrase in enumerate(g.PROTECTED):
            text = re.sub(re.escape(phrase), phrase.replace(" and ", f" \x01{index} "), text, flags=re.I)
        # "and, if available, the salary" belongs to what follows. "salary, if available" to what came before.
        marker = g.OPTIONAL.pattern
        text = re.sub(rf"(\band|\bplus|\balso|^)\s*,?\s*({marker})\s*,\s*", r"\1 \2 ", text, flags=re.I)
        text = re.sub(rf"\s*,\s*({marker})(?=\s*(?:,|$))", r" \1", text, flags=re.I)
        items = []
        for part in [word for piece in g.ITEM_SPLIT.split(text) for word in _split_run(piece)]:
            part = re.sub(r"\x01\d+", "and", part)
            part = re.sub(r"\x00(\d+)\x00", lambda m: brackets[int(m.group(1))], part)
            if part.strip(" .:-"):
                items.append(part.strip(" .:-"))
        return items

    def _fields(self, text: str) -> list[Wanted]:
        found: list[Wanted] = []
        text = g.LIST_LABEL.sub("", text)
        for raw in self._split_items(text):
            found += [f for part in self._alternatives(raw) if (f := self._field(part))]
        return found

    def _alternatives(self, raw: str) -> list[str]:
        """ "title/headline" is one field with two names, "phone or email" are two fields, "remote or onsite" is one."""
        parts = [part for part in g.ALTERNATIVES.split(raw) if part.strip()]
        if len(parts) < 2 or not all(re.fullmatch(r"[\w '-]+", part) for part in parts):
            return [raw]
        fields = [self._field(part) for part in parts]
        familiar = [
            part for part, wanted in zip(parts, fields, strict=True) if wanted and self._is_plain_field(part)
        ]
        meanings = {_meaning(wanted) for wanted in fields if wanted}
        return familiar if len(familiar) == len(parts) and len(meanings) > 1 else (familiar or parts)[:1]

    def _field(self, raw: str) -> Wanted | None:
        """One list item as a field, or None when it isn't one."""
        optional = bool(g.OPTIONAL.search(raw))
        required = bool(g.REQUIRED.search(raw))
        raw = g.REQUIRED.sub(" ", g.OPTIONAL.sub(" ", raw))
        note, kind = "", None
        if bracket := re.search(r"\(([^)]*)\)?", raw):
            inside = bracket.group(1).strip()
            kind = g.TYPE_WORDS.get(inside.lower())
            note = "" if kind or not inside else inside[:200]
            raw = f"{raw[: bracket.start()]} {raw[bracket.end() :]}"
        typed = re.match(r"^(.+?)\s*(?::|=| as an? | as )\s*([a-z/ ]+)$", raw.strip(), re.I)
        if typed and (named := g.TYPE_WORDS.get(typed.group(2).strip().lower())):
            raw, kind = typed.group(1), named
        if unit := re.search(
            r"\s+in\s+((?:usd|eur|gbp|chf|euros?|dollars?|pounds|us dollars|local currency|english|minutes|hours|days|kg|km|cm|inches|square (?:feet|meters|metres)|m2|sqm|percent)\b.*)$",
            raw,
            re.I,
        ):
            note = note or f"In {unit.group(1).strip()}"
            raw = raw[: unit.start()]
        text = _strip_item(
            re.sub(r"[\"'`“”*:?!]+", lambda m: "'" if m.group() == "'" else " ", raw).strip(" .,-")
        )
        for pattern, replacement in g.NATURAL:
            if pattern.match(text):
                text = pattern.sub(replacement, text)
                break
        if (plain := re.sub(r"^(?:is|are) ", "", text)).lower() in BOOLEAN_WORDS:
            text, kind = plain, kind or FieldType.BOOLEAN
        text = re.sub(r"'s\b", "", text).replace("'", " ")
        text = re.sub(
            r"\s+(?:when|that|which|where|who|so that|because|used|needed|required|shown|listed|displayed|given|mentioned)\b.*$",
            "",
            text,
            flags=re.I,
        )
        text = re.sub(
            r"\s+(?:(?:of|for|from|on|in|per|about|to)\s+(?:the|each|every|all|any|this|that|its|their|it|them)(?:\s+(?:one|page|site|website|web page|item|record|entry|listing|post|posting|ad|company'?s? site))?)$",
            "",
            text,
            flags=re.I,
        )
        text = re.sub(
            r"^(?:(?:the|a|an|its|their|his|her|each|every|all|any|full|exact|complete|both|of|for|current list of|list of|names? of the)\s+)+(?=\w)",
            lambda m: "" if "name" not in m.group().lower() else "name of ",
            text,
            flags=re.I,
        ).strip()
        if not text or g.FILLER_ITEM.match(text) or g.BROWSE_LEAD.match(text):
            return None
        if re.fullmatch(
            r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+|[a-z]+(?:[A-Z][a-z0-9]+)+", text
        ):  # an exact key such as published_at
            name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text).lower()
            return Wanted(name, kind or infer_type(name), required, optional, note)
        name = _field_name(text.lower())
        if not name:
            return None
        return Wanted(name, kind or infer_type(name), required, optional, note)

    # ------------------------------------------------------------------ results

    def _entity(self, noun: Noun, strength: int) -> None:
        if noun.entity is None:
            return
        request = self.request
        if noun.source and noun.source not in request.kinds:
            request.kinds.append(noun.source)
        if noun.entity == request.entity:
            self._strength = max(self._strength, strength)
            self._topics(noun.topics)
        elif strength > self._strength or request.entity is None:
            if request.entity and self._strength >= 2:
                request.other_entities.append(request.entity)
            request.entity, self._strength = noun.entity, strength
            self._topics(noun.topics)
        elif strength >= 2 or noun.known:
            request.other_entities.append(noun.entity)

    def _kind(self, noun: Noun) -> None:
        if noun.kind and noun.kind not in self.request.kinds:
            self.request.kinds.append(noun.kind)
        self.request.kind_word = self.request.kind_word or noun.word
        self._topics(noun.topics)

    def _add_fields(self, fields: Sequence[Wanted]) -> None:
        for wanted in fields:
            group = FIELD_GROUPS.get(wanted.name)
            for item in (
                [Wanted(n, infer_type(n), wanted.required, wanted.optional) for n in group]
                if group
                else [wanted]
            ):
                known = next((f for f in self.request.fields if f.name == item.name), None)
                if known:
                    known.required |= item.required
                    known.optional |= item.optional
                    known.description = known.description or item.description
                else:
                    self.request.fields.append(item)

    def _add_kind_fields(self, fields: Sequence[Wanted]) -> None:
        for wanted in fields:
            if all(f.name != wanted.name for f in self.request.kind_fields):
                self.request.kind_fields.append(wanted)

    def _settle(self) -> None:
        """Decides what bare lists meant, now that the record type is known or known to be missing."""
        request = self.request
        for items in self._loose:
            roles = [self._role(item) for item in items]
            if set(roles) == {"kind"}:
                for item in items:
                    self._kind(item.noun)
                continue
            lead = items[0]
            starts_with_record = roles[0] == "record" or (
                roles[0] == "unknown" and (lead.quantified or (lead.plural and "field" not in roles))
            )
            if starts_with_record and (
                request.entity is None or (roles[0] == "record" and "field" not in roles)
            ):
                self._entity(lead.noun, 1)
                items, roles = items[1:], roles[1:]
                if "field" not in roles:  # "jobs, events and images"
                    for item, role in zip(items, roles, strict=True):
                        if role == "kind":
                            self._kind(item.noun)
                        elif role == "record":
                            self._entity(item.noun, 1)
                        elif item.wanted:
                            self._add_fields([item.wanted])
                    continue
            named = {
                item.wanted.name
                for item, role in zip(items, roles, strict=True)
                if role == "field" and item.wanted
            }
            if "kind" in roles and named <= g.SITEWIDE:  # "all links and images"
                for item, role in zip(items, roles, strict=True):
                    if role == "kind":
                        self._kind(item.noun)
                    elif item.wanted:
                        self._add_fields([item.wanted])
                continue
            if roles == ["unknown"] and request.entity is None and not lead.quantified:
                continue  # one word nobody knows says nothing about records or fields
            # Next to real fields, a kind of content or an unknown noun is one more field.
            self._add_fields([item.wanted or _kind_field(item.noun) for item in items])
        self._guess_entity()
        self._name_prefix()
        self._rows_of_prices()
        known = {f.name: f for f in request.fields}
        for name in self._required + self._optional:
            if name not in known:
                known[name] = Wanted(name, infer_type(name))
                request.fields.append(known[name])
        for name in self._required:
            known[name].required, known[name].optional = True, False
        for name in self._optional:
            known[name].optional = True
        request.fields = [f for f in request.fields if f.name not in request.excluded]
        request.kinds = [k for k in request.kinds if k not in request.excluded]
        request.other_entities = [
            e
            for e in dict.fromkeys(request.other_entities)
            if e != request.entity and e not in {f.name for f in request.fields} and e not in request.excluded
        ]
        request.hints = list(dict.fromkeys(request.hints))
        if request.fields or request.kinds or request.entity:
            request.everything = False

    def _rows_of_prices(self) -> None:
        """A row per day needs its day, and beside "high" and "low" an "open" is no hour and a "volume" no litres."""
        request = self.request
        names = {f.name for f in request.fields}
        period = _PERIODS.get(request.entity or "")
        if period and names:  # "the close for every day"
            request.entity = None
        elif names >= _HIGH_LOW and request.entity is None and not names & _ROW_NAMES:
            period = "date"
        if period and period not in names:
            request.fields.insert(0, Wanted(period, infer_type(period)))
        for fields in (request.fields, request.kind_fields):  # the second for "... from the table"
            names = {f.name for f in fields}
            if names >= _HIGH_LOW or names & _MARKET_ONLY:
                for wanted in fields:
                    if wanted.type is FieldType.TEXT and wanted.name in _MARKET_FIGURES:
                        wanted.type = FieldType.NUMBER

    def _guess_entity(self) -> None:
        request = self.request
        if request.entity or not request.fields:
            return
        names = {f.name for f in request.fields}
        for name in [f.name for f in request.fields]:  # "product names and prices"
            prefix, _, last = name.rpartition("_")
            noun = g.PHRASES.get(prefix.replace("_", " "))
            if (
                last in NAME_WORDS | {"price", "date", "description", "rating"}
                and noun
                and noun[0] == "entity"
                and noun[1] not in ("item", "category", "page", "link")
            ):
                request.entity = noun[1]
                return
        if len(names) == 1 and (
            match := re.fullmatch(
                r"(?!sale|list|original|old|new|unit|total|asking|regular|average|launch|base|starting|final|current)([a-z]+)_price",
                *names,
            )
        ):
            request.entity, request.fields[0].name = match.group(1), "price"  # "gpu prices"
            return
        contact = {"email", "phone", "address", "name", "fax", "website"}
        if names & {"email", "phone"} and names <= contact:
            request.entity = "contact"
        elif names <= {
            "page_title",
            "meta_description",
            "canonical_url",
            "h1",
            "meta_keywords",
            "headings",
            "heading",
            "url",
        } and names != {"url"}:
            request.entity = "page"
        elif names <= {"url", "text", "link_text"} and "url" in names:
            request.entity = "link"
            if names == {"url"}:
                request.fields = []  # the usual fields of a link are more useful than the bare address
        elif (
            {"author", "title"} <= names
            and names & {"date", "published_date", "text", "content", "body", "summary"}
            and "price" not in names
        ):
            request.entity = "article"
        elif {"rating", "author"} <= names or ("reviewer" in names):
            request.entity = "review"
        else:
            request.entity = next((entity for entity, signs in g.GIVEAWAYS if names & signs), None)

    def _name_prefix(self) -> None:
        """ "product prices" is just the price once products are the records. "product name" and "job title" stay."""
        request = self.request
        entity = ENTITY_BY_NAME.get(request.entity or "")
        prefixes = (
            {slug(singular(p)) for p in entity.phrases if " " not in p} if entity else {request.entity or ""}
        )
        seen: set[str] = set()
        kept = []
        for wanted in request.fields:
            prefix, _, rest = wanted.name.partition("_")
            if (
                rest
                and prefix in prefixes
                and rest not in NAME_WORDS
                and rest in g.FIELD_SLUGS | set(ALIASES)
                and rest not in ("type", "id", "code", "count", "number")
            ):
                wanted.name = ALIASES.get(rest, rest)
                wanted.type = infer_type(wanted.name)
            if wanted.name in ("authors", "artists") and request.entity in (
                "quote",
                "article",
                "review",
                "comment",
                "song",
            ):
                wanted.name, wanted.type = (
                    wanted.name[:-1],
                    FieldType.TEXT,
                )  # plural only because the records are
            if wanted.name not in seen:
                seen.add(wanted.name)
                kept.append(wanted)
        request.fields = kept


def _is_plural(text: str) -> bool:
    words = text.lower().split()
    return bool(words) and singular(words[-1]) != words[-1]


# Figures that only markets have. Next to one of them, or to "high" and "low", the others are figures too.
_MARKET_ONLY = frozenset(
    [
        "ltp", "vwap", "open_interest", "previous_close", "prev_close", "adj_close", "adjusted_close", "eps",
        "pe_ratio", "pb_ratio", "dividend_yield", "week_high_52", "week_low_52", "high_52w", "low_52w", "day_high", "day_low",
        "implied_volatility",
    ]
)  # fmt: skip
_MARKET_FIGURES = _MARKET_ONLY | {
    "open", "high", "low", "close", "last", "volume", "average_volume", "change", "change_in_open_interest",
    "bid", "ask", "strike", "iv", "pe", "pb", "beta", "roe", "roa", "roce", "delta", "gamma", "theta", "vega",
}  # fmt: skip
_DAY_PRICES = {
    "high", "low", "close", "volume", "symbol", "ticker", "change", "last", "bid", "ask", "vwap",
}  # fmt: skip
_HIGH_LOW = {"high", "low"}
# Fields that say which day or stock a row of prices is about
_ROW_NAMES = {
    "date", "time", "week", "month", "quarter", "year", "symbol", "ticker", "name", "company", "title", "index", "pair",
}  # fmt: skip
_PERIODS = {"date": "date", "day": "date"} | {name: name for name in ("week", "month", "quarter", "year")}


def _split_run(text: str) -> list[str]:
    """ "name price image" without commas is three fields. "company phone number" is one."""
    words = text.lower().split()
    names = [singular(w) for w in words]
    pairs = {f"{a}_{b}" for a, b in pairwise(names)}
    slugs = g.FIELD_SLUGS | _DAY_PRICES if "dayopen" in words else g.FIELD_SLUGS
    if (
        len(words) < 3
        or not all(n in slugs or w in slugs for n, w in zip(names, words, strict=True))
        or pairs & g.FIELD_SLUGS
    ):
        return [text]
    return words


def _strip_item(text: str) -> str:
    """Removes a verb from a list item only when it can't be part of the name, as in "list price" or "make"."""
    text = g.ITEM_LEAD.sub("", text.strip(" ,:;"), count=1)
    return g.ITEM_VERB.sub("", text, count=1).strip() or text.strip()


def _strip_lead(text: str) -> str:
    """Removes politeness and verbs: "Please find and extract all the" -> "all the"."""
    text = text.strip(" ,:;")
    while True:
        shorter = g.LEAD_IN.sub("", text, count=1)
        shorter = g.LEAD_VERB.sub("", shorter, count=1) if shorter.strip() else shorter
        if shorter == text or not shorter.strip():
            return shorter.strip()
        text = shorter.strip()


def _field_name(text: str) -> str:
    """A snake_case key from a phrase: "link to the product page" -> url, "name of the company" -> company_name."""
    text = re.sub(r"[^\w\s&/+-]", " ", text).strip()
    if link := re.match(
        r"^(?:direct |full )?(?:link|url|hyperlink|address)s?\s+(?:to|of|for)\s+(?:the\s+|its\s+|their\s+|each\s+)?(?:full |original |individual )?(.*)$",
        text,
    ):
        target = link.group(1).strip()
        if re.fullmatch(
            r"(?:\w+ )?(?:page|detail page|details page|details|source|original|item|listing|article|post|posting|product|job|job posting|ad|entry|record|event|recipe|book|it|them|more info(?:rmation)?|website|site)?",
            target,
        ) and not target.startswith("company"):
            return "url"
        if target in ("apply", "application", "application form", "application page"):
            return "application_url"
        return slug(f"{target} url")
    if owned := re.match(
        r"^(name|title|date|price|type|location|size|address|url|color|colour|description|email|phone number|website|year|level|years|time|status) of (?:the |a |an |each |its )?(.+)$",
        text,
    ):
        what, owner = owned.groups()
        if what == "years":
            return "years_of_experience" if owner == "experience" else slug(text)
        if resolve_noun(owner).known and what not in ("name", "title", "website"):
            text = what
        else:
            text = f"{owner} {what}" if len(owner.split()) <= 3 else what
    words = [
        w
        for w in re.findall(r"[\w&+]+", text.replace("-", " ").replace("/", " "))
        if w not in ("the", "a", "an", "their", "its", "any", "all", "&")
    ]
    if not words or len(words) > 6 or all(len(w) < 2 for w in words):
        found = _known_field_in(words)
        return found
    if words[-1] not in KEEP_PLURAL and words[-1] not in LIST_WORDS and " ".join(words) not in BOOLEAN_WORDS:
        words[-1] = singular(words[-1])
    if words[-1] == "sizes" and len(words) > 1:
        words[-1] = "size"
    if words[-1] == "list" and words[-2:-1] and plural(singular(words[-2])) in LIST_WORDS:
        words = [*words[:-2], plural(singular(words[-2]))]  # "ingredient list"
    if (
        words[-1] == "links"
        and len(words) > 1
        and words[-2] not in ("social", "related", "external", "internal", "media")
    ):
        words[-1] = "link"
    if words[0][0].isdigit() and len(words) > 1:
        words = [*words[1:], words[0]]  # "24h change" -> change_24h
    name = slug(" ".join(words))[:60].strip("_")
    if not re.match(r"^[a-z]", name):
        return ""
    if name in ALIASES:
        return ALIASES[name]
    single = slug(" ".join([*words[:-1], singular(words[-1])]))
    if single in ALIASES:
        return ALIASES[single]
    if name in ("image", "images"):
        return name
    return name


def _known_field_in(words: list[str]) -> str:
    """The longest familiar field inside a rambling description, or nothing."""
    for size in range(min(3, len(words)), 0, -1):
        for start in range(len(words) - size + 1):
            candidate = slug(" ".join([*words[start : start + size - 1], singular(words[start + size - 1])]))
            if candidate in g.FIELD_SLUGS:
                return ALIASES.get(candidate, candidate)
    return ""


def _meaning(wanted: Wanted) -> str:
    last = wanted.name.rpartition("_")[2]
    return "name" if last in NAME_WORDS else g.MEANINGS.get(wanted.name, wanted.name)


def _kind_field(noun: Noun) -> Wanted:
    name = {
        "media": "image",
        "documents": "document_url",
        "tables": "table",
        "structured": "metadata",
        "api": "api_url",
    }.get(noun.kind or "", noun.entity or "item")
    return Wanted(name, infer_type(name))


__all__ = ["Filter", "Noun", "Request", "Wanted", "parse_instruction", "resolve_noun", "sentences"]
