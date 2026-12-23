"""Find lists of records on a page without selectors, and read each field from them.

1. Group sibling elements that look alike (same tag and classes), also across containers, and split flat sequences such as
   heading, paragraph, heading, paragraph into segments.
2. Read the facts of a sample of items. Facts at the same place in every item form a column.
3. Score every column against every field: class names, labels and icons first, then value types and position.
4. Read all items with the winning columns, look for typed values that sit elsewhere in some items, and keep the items
   that add up to a record.

The group that yields the most and best records wins. Navigation, footers and related lists were removed before.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from omniscrape.contracts import RecordDraft
from omniscrape.enums import FieldType
from omniscrape.extraction import values
from omniscrape.extraction.dom import CONTENT, HEADINGS, INLINE, Dom, Node
from omniscrape.extraction.facts import SEPARATORS, Fact, FactReader, evidence, signature
from omniscrape.extraction.schema_match import (
    FieldProfile,
    Found,
    SchemaProfile,
    fit,
    is_another_kind,
    judge,
    strong_fields,
    tidy,
)
from omniscrape.extraction.text import absolute_url, tokens
from omniscrape.extraction.vocab import family_of_words

MAX_ITEMS = 3000
_SAMPLE = 24
_APPLY = re.compile(r"\b(?:apply|bewerben|postuler|candidater|solicitar|aplicar|inscribirse)\b", re.I)
_DETAILS = re.compile(r"\b(?:view|details?|read more|learn more|see|more|open|mehr|voir|ver)\b", re.I)
_REVIEW_WORDS = frozenset(["review", "comment", "testimonial", "reply", "feedback"])
_OLD_PRICE = re.compile(
    r"\b(?:old|was|original|regular|strike|compare|rrp|msrp|before|previous|crossed|list)\b", re.I
)
_BY = re.compile(r"^(?:(?:written|posted|published)\s)?(?:by|von|par|por)\s+[A-ZÀ-Þ]", re.I)
_NO_TEXT_ATTRS = frozenset({"href", "src", "mailto", "tel", "datetime", "rating"})


@dataclass
class Column:
    key: str
    facts: dict[int, Fact] = field(default_factory=dict)  # item number -> fact

    @property
    def first(self) -> Fact:
        return next(iter(self.facts.values()))


@dataclass
class Choice:
    """A field read from a column, with the evidence score."""

    column: str
    score: float


@dataclass
class Group:
    items: list[Node]
    quality: float = 0.0
    records: list[RecordDraft] = field(default_factory=list)
    clear: bool = False  # the page's own names or labels back it up


# --------------------------------------------------------------------------- finding groups


def find_groups(dom: Dom, limit: int = 30) -> list[list[Node]]:
    """Sets of look-alike elements in the main content, the most promising first."""
    groups: dict[tuple[Any, ...], list[Node]] = {}
    for node in dom.root.walk():
        if node.region != CONTENT or node.size < 20:
            continue
        kids = [
            child
            for child in node.children
            if child.region == CONTENT and (child.size or child.tag in ("a", "div", "li"))
        ]
        if len(kids) < 2:
            if kids and len(kids[0].classes) and kids[0].size >= 15 and kids[0].tag not in INLINE:
                kid = kids[0]  # a grid cell that holds one card, or a list with a single result
                groups.setdefault((kid.tag, kid.classes, node.tag, node.classes, kid.depth), []).append(kid)
            continue
        by_tag: dict[str, list[Node]] = {}
        for kid in kids:
            by_tag.setdefault(kid.tag, []).append(kid)
        grouped = 0
        for tag, members in by_tag.items():
            if tag in HEADINGS or tag in ("br", "hr", "dt", "dd", "td", "th", "option"):
                continue
            grouped = max(grouped, _group_members(groups, node, tag, members))
        if len(kids) >= 4 and grouped < len(kids) * 0.8:
            segments = _segments(node, kids)
            if segments:
                groups[("segments", id(node))] = segments
    ranked = [
        members for members in groups.values() if sum(member.size for member in members) / len(members) >= 12
    ]
    ranked.sort(
        key=lambda members: (
            -sum(min(member.size, 1500) for member in members) * (1 if len(members) > 1 else 0.2)
        )
    )
    return ranked[:limit]


def _group_members(
    groups: dict[tuple[Any, ...], list[Node]], node: Node, tag: str, members: list[Node]
) -> int:
    above = node.parent.classes if node.parent else ()
    base = (node.tag, node.classes, above, node.depth)
    sets = [set(member.classes) for member in members]
    common = set.intersection(*sets)
    if common or not any(sets):
        groups.setdefault((tag, tuple(sorted(common)), *base), []).extend(members)
        return len(members)
    clusters: dict[tuple[str, ...], list[Node]] = {}
    for member in members:
        clusters.setdefault(member.classes, []).append(member)
    if len(clusters) > len(members) * 0.6:  # classes that differ on every item say nothing
        groups.setdefault((tag, "mixed", *base), []).extend(members)
        return len(members)
    for classes, cluster in clusters.items():
        groups.setdefault((tag, classes, *base), []).extend(cluster)
    return max(map(len, clusters.values()))


def _segments(node: Node, kids: list[Node]) -> list[Node]:
    """Split a flat run of siblings into items that each start with the same kind of element."""
    signs = [signature(kid) for kid in kids]
    counts = Counter(signs)
    heading = next(
        (s for s, count in counts.most_common() if count >= 2 and s.split(".")[0] in HEADINGS), None
    )
    start = heading or next((s for s in signs if counts[s] >= 3), None)
    if not start or node.tag in ("dl", "p"):
        return []
    positions = [index for index, sign in enumerate(signs) if sign == start]
    gaps = [right - left for left, right in itertools.pairwise(positions)]
    if not gaps or sum(1 for gap in gaps if gap > 1) < len(gaps) * 0.7:
        return []
    typical = sorted(gaps)[len(gaps) // 2]
    items = []
    for index, position in enumerate(positions):
        end = positions[index + 1] if index + 1 < len(positions) else min(len(kids), position + max(gaps))
        part = kids[position:end]
        item = Node(part[0].el, "div", node, CONTENT, node.depth + 1)
        item.parts = list(part)
        item.size = sum(kid.size for kid in part)
        items.append(item)
    return items if typical <= 40 else []


# --------------------------------------------------------------------------- reading columns


def read_columns(items: Sequence[Node], profile: SchemaProfile, indexes: Sequence[int]) -> dict[str, Column]:
    columns: dict[str, Column] = {}
    reader = FactReader(profile, limit=160)
    for index in indexes:
        for fact in reader.read(items[index]):
            columns.setdefault(fact.key, Column(fact.key)).facts.setdefault(index, fact)
    return columns


def allowed(fp: FieldProfile, fact: Fact) -> bool:
    """Links answer URL fields, pictures answer image fields, text answers the rest."""
    kind, attr = fp.kind, fact.attr
    if kind is FieldType.URL:
        return attr in ("href", "content", "data") or (
            attr == "" and fact.text.startswith(("http://", "https://", "www."))
        )
    if kind is FieldType.IMAGE:
        return attr in ("src", "content", "data")
    if kind is FieldType.EMAIL:
        return attr in ("mailto", "", "content", "data")
    if kind is FieldType.PHONE:
        return attr in ("tel", "", "content", "data")
    if kind is FieldType.DATE:
        return attr in ("datetime", "", "content", "data", "aria")
    if fp.concept == "rating":
        return attr in ("rating", "", "content", "data", "aria")
    if attr in ("content", "data"):
        return kind is not FieldType.TEXT or fp.generic is False or attr == "content"
    return attr not in _NO_TEXT_ATTRS


def typed(fp: FieldProfile, text: str) -> bool:
    """The value alone shows what it is, without any label."""
    if (
        fp.concept in ("salary", "price", "date_posted", "date", "start_date", "email", "phone")
        or fp.concept is None
    ):
        if fp.kind is FieldType.CURRENCY and not fp.ident.rest:
            money = values.find_money(text)
            if money is None or not values.is_money(text):
                return False
            return (
                values.is_pay(money)
                if fp.concept == "salary"
                else money.period in (None, "month", "night", "day")
            )
        if fp.kind is FieldType.DATE and fp.concept and not fp.ident.rest:
            return values.is_date(text)
        if fp.kind is FieldType.EMAIL:
            return values.find_email(text) is not None and len(text) < 100
        if fp.kind is FieldType.PHONE:
            return values.find_phone(text) is not None and len(text) < 40
        return False
    recognizer = {
        "location": values.is_place, "employment_type": values.is_employment_type, "experience": values.is_experience, "department": values.is_department,
        "rating": lambda t: values.find_rating(t) is not None and len(t) < 40, "city": values.is_place, "symbol": values.is_ticker,
    }.get(fp.concept)  # fmt: skip
    return bool(recognizer and not fp.ident.rest and recognizer(text))


def _score_column(profile: SchemaProfile, fp: FieldProfile, column: Column, count: int, base: str) -> float:
    facts = list(column.facts.values())
    first = facts[0]
    if not allowed(fp, first):
        return 0.0
    clear = max(evidence(profile, fp, fact) for fact in facts[:3])
    if (
        fp.concept == "price"
        and clear
        and (
            _is_struck(first)
            or any(_OLD_PRICE.search(name.replace("-", " ").replace("_", " ")) for name, _ in first.hints)
        )
    ):
        return 0.0
    fitted = [
        value
        for fact in facts
        if (value := fit(fp, fact.text, base, labelled=clear >= 0.5)) not in (None, "", [])
    ]
    if not fitted:
        return 0.0
    rate = len(fitted) / len(facts)
    support = len(facts) / count
    if clear >= 0.4:
        if rate < 0.25:
            return 0.0
        score = clear * (0.75 + 0.25 * rate)
    else:
        score = _infer(profile, fp, column, fitted, rate)
        if score:
            score = max(score, clear)
    if not score:
        return 0.0
    score *= shape_factor(fp, first)
    if first.segment and not first.label:
        score *= 0.95
    if fp.concept == "title":
        score *= 0.5 + 0.5 * min(1.0, support)
    return score


def shape_factor(fp: FieldProfile, fact: Fact) -> float:
    """Prefer the smallest element that holds the whole value, and a price that shows its currency."""
    if fact.label or fp.long:
        return 1.0
    whole = False
    factor = 1.0
    if fp.kind is FieldType.CURRENCY:
        money = values.find_money(fact.text)
        whole = money is not None and money.start == 0 and money.end == len(fact.text)
        factor = 1.0 if money else 0.75
    if fact.composite:
        factor *= 0.97 if whole else 0.88 if fp.kind is FieldType.TEXT else 0.75
    return factor


def _infer(profile: SchemaProfile, fp: FieldProfile, column: Column, fitted: list[Any], rate: float) -> float:
    """Score from value types and position when the page names nothing."""
    facts = list(column.facts.values())
    first = facts[0]
    if first.label:
        return 0.0
    distinct = len({str(value) for value in fitted}) / len(fitted)
    if fp.concept == "title" and not fp.ident.rest:
        if rate < 0.7 or (distinct < 0.5 and len(facts) > 3) or first.attr:
            return 0.0
        words = sum(len(str(value).split()) for value in fitted) / len(fitted)
        if words > 25:
            return 0.0
        if first.heading:
            return 0.8 - first.heading * 0.005
        if any(up.tag == "a" for up in (first.node, first.node.parent) if up) or any(
            child.tag == "a" for child in first.node.children
        ):
            return 0.62 + min(words, 8) * 0.005
        return 0.5 if first.node.tag in ("strong", "b") else 0.0
    if fp.concept == "description" and not first.attr:
        length = sum(len(str(value)) for value in fitted) / len(fitted)
        varied = distinct > 0.6 or (
            distinct > 0.1 and distinct * len(fitted) >= 4
        )  # people do post the same thing twice
        prose = (
            length >= 40
            and varied
            and first.node.tag in ("p", "div", "span", "section")
            and not first.heading
        )
        return 0.55 if prose else 0.0
    if fp.concept == "image" and not fp.ident.owner and first.attr == "src":
        return 0.7 if distinct >= 0.5 or len(fitted) < 3 else 0.0
    if fp.concept == "author" and first.attr == "":
        return 0.75 if sum(1 for fact in facts if _BY.match(fact.text)) >= len(facts) * 0.6 else 0.0
    if first.attr in ("data", "href", "src"):
        return 0.0
    hits = sum(1 for fact in facts if typed(fp, fact.text)) / len(facts)
    if hits < 0.6:
        return 0.0
    if fp.concept == "price" and _is_struck(first):
        return 0.0
    ceiling = {"location": 0.62, "department": 0.5, "city": 0.5}.get(fp.concept or "", 0.7)
    return ceiling * (0.8 + 0.2 * hits)


def _is_struck(fact: Fact) -> bool:
    node: Node | None = fact.node
    for _ in range(3):
        if node is None:
            return False
        if node.tag in ("del", "s", "strike"):
            return True
        node = node.parent
    return False


def choose_columns(
    profile: SchemaProfile, columns: dict[str, Column], count: int, base: str
) -> dict[str, Choice]:
    """One column per field, best evidence first. A column of text serves one field only."""
    scored = []
    for fp in profile.fields:
        for column in columns.values():
            score = _score_column(profile, fp, column, count, base)
            if score >= 0.35:
                fact = column.first
                depth = min(column.key.count("/"), 12)
                scored.append(
                    (
                        round(score, 3),
                        len(column.facts),
                        0 if fact.composite else 1,
                        depth,
                        -fact.order,
                        fp.name,
                        column.key,
                    )
                )
    scored.sort(reverse=True)
    chosen: dict[str, Choice] = {}
    used: list[Column] = []
    for score, _, _, _, _, name, key in scored:
        column = columns[key]
        if name in chosen or any(_same_values(column, other) for other in used):
            continue
        chosen[name] = Choice(key, score)
        used.append(column)
    _infer_company(profile, columns, chosen, used, count)
    _infer_links(profile, columns, chosen, count, base)
    return chosen


def _same_values(left: Column, right: Column) -> bool:
    """Both columns hold the same text, such as a heading and the link inside it."""
    if left.key == right.key:
        return True
    if left.first.attr in ("href", "src") or right.first.attr in ("href", "src"):
        return False
    shared = left.facts.keys() & right.facts.keys()
    return (
        bool(shared)
        and sum(1 for index in shared if left.facts[index].text == right.facts[index].text)
        >= len(shared) * 0.8
    )


def _infer_company(
    profile: SchemaProfile,
    columns: dict[str, Column],
    chosen: dict[str, Choice],
    used: list[Column],
    count: int,
) -> None:
    """The unnamed short text between title and location is the company, or any column full of "Inc" and "GmbH"."""
    fp = profile.by_concept.get("company")
    title = profile.by_concept.get("title")
    if not fp or fp.name in chosen or fp.ident.owner or not title or title.name not in chosen:
        return
    location = profile.by_concept.get("location")
    after = columns[chosen[title.name].column].first.order
    before = (
        columns[chosen[location.name].column].first.order if location and location.name in chosen else None
    )
    best: tuple[float, str] | None = None
    for column in columns.values():
        first = column.first
        facts = list(column.facts.values())
        if (
            first.attr
            or first.label
            or first.composite
            or len(facts) < count * 0.6
            or any(_same_values(column, other) for other in used)
        ):
            continue
        texts = [fact.text for fact in facts]
        if sum(1 for text in texts if SEPARATORS.search(text)) > len(texts) * 0.3:
            continue  # a whole line such as "Acme · Berlin · Full-time"; its parts are judged one by one
        if any(not fit(fp, text) or len(text) > 60 for text in texts) or any(
            _unlike_company(text) for text in texts
        ):
            continue
        corporate = sum(1 for text in texts if values.is_corporate(text)) / len(texts)
        between = before is not None and after < first.order < before
        score = (
            0.6
            if corporate >= 0.25
            else 0.45
            if between and sum(t[:1].isupper() for t in texts) >= len(texts) * 0.8
            else 0.0
        )
        if score and (best is None or score > best[0]):
            best = (score, column.key)
    if best:
        chosen[fp.name] = Choice(best[1], best[0])


def _unlike_company(text: str) -> bool:
    return (
        values.is_place(text)
        or values.is_department(text)
        or values.is_call_to_action(text)
        or values.is_experience(text)
        or text.isdigit()
        or len(text.split()) > 6
    )


def _infer_links(
    profile: SchemaProfile, columns: dict[str, Column], chosen: dict[str, Choice], count: int, base: str
) -> None:
    """Which link opens the record itself, and which one applies for it."""
    title = profile.by_concept.get("title")
    title_column = columns[chosen[title.name].column] if title and title.name in chosen else None
    links = [column for column in columns.values() if column.first.attr == "href" and not column.first.label]
    opened: dict[int, set[str | None]] = {}
    for column in links:
        for index, fact in column.facts.items():
            opened.setdefault(index, set()).add(absolute_url(fact.text, base))
    same_target = (
        bool(opened) and sum(1 for targets in opened.values() if len(targets) == 1) >= len(opened) * 0.8
    )
    own: tuple[float, str] | None = None
    for column in links:
        facts = column.facts
        targets = {absolute_url(fact.text, base) for fact in facts.values()} - {None}
        if not targets or (len(targets) < len(facts) * 0.7 and count > 1):
            continue
        words = column.first.link_text
        if _APPLY.search(words):
            continue
        shared = facts.keys() & title_column.facts.keys() if title_column else set()
        if (
            shared
            and title_column
            and sum(1 for i in shared if _linked(title_column.facts[i].node, facts[i].node))
            >= len(shared) * 0.7
        ):
            score = 0.85
        elif same_target:
            score = 0.8
        elif _DETAILS.search(words) and len(words) < 40:
            score = 0.72
        else:
            continue
        if own is None or score > own[0]:
            own = (score, column.key)
    if own:
        chosen["_url"] = Choice(own[1], own[0])
    fp = profile.by_concept.get("url")
    if fp and own and chosen.get(fp.name, Choice("", 0)).score < own[0]:
        chosen[fp.name] = Choice(own[1], own[0])
    apply = profile.by_concept.get("application_url")
    if apply and chosen.get(apply.name, Choice("", 0)).score < 0.9:
        best = next(
            (
                column
                for column in links
                if sum(1 for f in column.facts.values() if _APPLY.search(f.link_text))
                >= len(column.facts) * 0.6
            ),
            None,
        )
        if best:
            chosen[apply.name] = Choice(best.key, 0.92)
        elif own and apply.name not in chosen:
            chosen[apply.name] = Choice(
                own[1], 0.5
            )  # the opening's own page is where people apply when no other link is given


def _linked(title: Node, link: Node) -> bool:
    return title.within(link) or (link.within(title) and link.size >= title.size * 0.6)


# --------------------------------------------------------------------------- reading records


def read_group(items: list[Node], profile: SchemaProfile, base: str) -> Group:
    group = Group(items)
    count = len(items)
    step = max(1, count // _SAMPLE)
    sample = list(range(0, count, step))[:_SAMPLE]
    columns = read_columns(items, profile, sample)
    if not columns:
        return group
    chosen = choose_columns(profile, columns, len(sample), base)
    fields = {name: choice for name, choice in chosen.items() if name != "_url"}
    if not judge(profile, {name: choice.score for name, choice in fields.items()}):
        return group
    if not _convincing(profile, columns, fields, items):
        return group
    group.clear = any(
        choice.score >= 0.75 and not _field(profile, name).generic for name, choice in fields.items()
    )
    if count > len(sample):
        columns = read_columns(items, profile, range(min(count, MAX_ITEMS)))
    records = []
    for index in range(min(count, MAX_ITEMS)):
        record = _read_item(profile, columns, chosen, index, base)
        if record:
            records.append(record)
    if len(records) < max(1, min(count, MAX_ITEMS) * 0.3):
        return group
    group.records = records
    group.quality = sum(record.confidence * _filled(record, profile) for record in records)
    return group


def _field(profile: SchemaProfile, name: str) -> FieldProfile:
    return next(fp for fp in profile.fields if fp.name == name)


def _filled(record: RecordDraft, profile: SchemaProfile) -> float:
    share = sum(1 for fp in profile.fields if fp.name in record.data) / len(profile.fields)
    return share * share


# "2.19.0", "Apr 29, 2021 2 files" and "3 comments" are lines of a history or a counter, never the name of a record.
_ONLY_A_NUMBER = re.compile(
    r"^(?:(?:v|version|release)?\s*\d[\d.,\-/]*(?:\s?(?:rc|a|b|alpha|beta|post|dev)[.\d]*)?$"
    r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}\b"
    r"|\d+\s+(?:release |new )?(?:files?|comments?|items?|results?|views?|replies|releases?|versions?)$)",
    re.I,
)


def _convincing(
    profile: SchemaProfile, columns: dict[str, Column], fields: dict[str, Choice], items: list[Node]
) -> bool:
    """Guard against lists that only look like records: link lists, comment threads, spec sheets."""
    if profile.family != "review":
        for node in [items[0], *list(items[0].ancestors())[:3]]:
            if (
                _REVIEW_WORDS
                & {word for name in (*node.classes, node.id, node.get("itemprop")) for word in tokens(name)}
                and not node.holds_main
            ):
                return False
    link = next((node.get("href") for node in items[0].walk() if node.tag == "a" and node.get("href")), "")
    path = "" if "://" in link else "/".join(link.split("?")[0].split("/")[:-1])
    says = (*items[0].classes, items[0].id, items[0].get("itemtype").rsplit("/", 1)[-1])
    if is_another_kind(profile, *says) and is_another_kind(profile, path):
        return False
    if (
        is_another_kind(profile, *says, path)
        and strong_fields(profile, {k: c.score for k, c in fields.items()}) < 2
    ):
        return False
    title = profile.by_concept.get("title")
    if title and title.name in fields:
        names = [fact.text.strip() for fact in columns[fields[title.name].column].facts.values()]
        if sum(bool(_ONLY_A_NUMBER.match(name)) for name in names) * 2 > len(names):
            return False  # a history of releases or a list of years, not records with a name
    if profile.specific:
        return True
    if not title or title.name not in fields:
        return len(fields) >= 2
    column = columns[fields[title.name].column]
    if column.first.heading or fields[title.name].score >= 0.85 or len(fields) >= 3:
        return True
    texts = [fact.text for fact in column.facts.values()]
    return len(items) >= 5 and sum(len(text.split()) for text in texts) / len(texts) >= 3


def _read_item(
    profile: SchemaProfile, columns: dict[str, Column], chosen: dict[str, Choice], index: int, base: str
) -> RecordDraft | None:
    data: dict[str, Any] = {}
    scores: dict[str, float] = {}
    taken: set[str] = set()
    for fp in profile.fields:
        choice = chosen.get(fp.name)
        fact = columns[choice.column].facts.get(index) if choice else None
        if not choice or not fact:
            continue
        value = fit(fp, fact.text, base, labelled=choice.score >= 0.5)
        if value not in (None, "", []):
            data[fp.name], scores[fp.name] = tidy(value), choice.score
            taken.add(fact.text)
    leftovers = [
        fact for column in columns.values() if (fact := column.facts.get(index)) and fact.text not in taken
    ]
    for fp in profile.fields:
        if fp.name in data:
            continue
        found = _elsewhere(profile, fp, leftovers, base)
        if found:
            data[fp.name], scores[fp.name] = tidy(found.value), found.score
    confidence = judge(profile, scores)
    if not confidence:
        return None
    own = chosen.get("_url")
    fact = columns[own.column].facts.get(index) if own else None
    link = absolute_url(fact.text, base) if fact else None
    url_field = profile.by_concept.get("url")
    if link and not (url_field and data.get(url_field.name) == link):
        data["_url"] = link
    return RecordDraft(profile.spec.entity, data, "repeated_blocks", confidence)


def _elsewhere(profile: SchemaProfile, fp: FieldProfile, facts: list[Fact], base: str) -> Found | None:
    """A labelled or clearly typed value that this item keeps at another place than the others."""
    best: Found | None = None
    for fact in facts:
        if not allowed(fp, fact):
            continue
        clear = evidence(profile, fp, fact)
        if clear >= 0.7:
            score = clear * 0.9
        elif (
            not fact.attr
            and not fact.label
            and not fact.composite
            and typed(fp, fact.text)
            and not _is_struck(fact)
        ):
            score = 0.55
        elif fact.attr in ("mailto", "tel") and fp.kind in (FieldType.EMAIL, FieldType.PHONE):
            score = 0.75
        else:
            continue
        if best is None or score > best.score:
            value = fit(fp, fact.text, base, labelled=clear >= 0.5)
            if value not in (None, "", []):
                best = Found(value, score)
    return best


# --------------------------------------------------------------------------- entry point


def extract_repeated(dom: Dom, profile: SchemaProfile, base: str) -> tuple[list[RecordDraft], list[Node]]:
    """Records from the best list on the page, and the elements they came from."""
    candidates: list[Group] = []
    singles: list[list[Node]] = []
    for items in find_groups(dom):
        if len(items) == 1:
            singles.append(items)
            continue
        group = read_group(items, profile, base)
        if (
            group.records
            and (len(group.records) > 2 or group.clear)
            and (len(group.records) > 1 or _titled(group, profile))
        ):
            candidates.append(group)
    if not candidates:
        for items in singles[:12]:
            if not _is_card(items[0], profile):
                continue
            group = read_group(items, profile, base)
            if (
                _titled(group, profile)
                and group.records
                and group.clear
                and group.records[0].data.get("_url", base) != base
            ):
                candidates.append(group)
    if not candidates:
        return [], []
    candidates.sort(key=lambda group: -group.quality)
    best = candidates[0]
    picked = [best]
    strength = best.quality / len(best.records)
    for group in candidates[1:]:  # "Featured" and "All jobs" are often built differently
        if (
            group.clear
            and group.quality / len(group.records) >= strength * 0.7
            and not _overlaps(group.items, picked)
        ):
            picked.append(group)
    picked.sort(key=lambda group: _position(group.items[0]))
    records = [record for group in picked for record in group.records]
    return records, [item for group in picked for item in group.items]


def _titled(group: Group, profile: SchemaProfile) -> bool:
    """A single block without a title is a byline or an info box, not a record of its own."""
    title = profile.by_concept.get("title")
    return title is None or any(record.data.get(title.name) for record in group.records)


def _is_card(node: Node, profile: SchemaProfile) -> bool:
    """A lone element that is named like a list item: a results page with one result."""
    words = {word for name in node.classes for word in tokens(name)}
    named = bool(words & {"card", "item", "listing", "result", "entry", "row", "teaser", "tile"}) or any(
        family_of_words((word, "x")) == profile.family for word in words if profile.family
    )
    return named and not node.holds_main


def _overlaps(items: list[Node], picked: list[Group]) -> bool:
    taken = {id(node) for group in picked for item in group.items for node in item.walk()}
    above = {id(up) for group in picked for item in group.items for up in item.ancestors()}
    return any(
        id(item) in taken or id(item) in above or any(id(part) in taken for part in item.children)
        for item in items
    )


def _position(node: Node) -> tuple[int, ...]:
    path = []
    while node.parent is not None:
        siblings = node.parent.parts
        path.append(next((index for index, part in enumerate(siblings) if part is node), 0))
        node = node.parent
    return tuple(reversed(path))
