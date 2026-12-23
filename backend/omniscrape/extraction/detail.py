"""Read the one record a detail page is about: its heading, labelled values, sections, and typed values in the text."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from omniscrape.contracts import PageDocument, RecordDraft
from omniscrape.enums import FieldType
from omniscrape.extraction import values
from omniscrape.extraction.dom import SIDE, Dom, Node, dom_of
from omniscrape.extraction.facts import Fact, FactReader, evidence, image_source
from omniscrape.extraction.repeated import _APPLY, _is_struck, allowed, shape_factor, typed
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
from omniscrape.extraction.text import absolute_url, clean
from omniscrape.extraction.vocab import FAMILY_OF_TYPE, families_match

_SALARY_CONTEXT = re.compile(
    r"salar|compensation|\bpay\b|\bota?e\b|wage|gehalt|vergütung|remuneration|base|earn|rémunération|salario|stipend|package",
    re.I,
)
_NOT_SALARY = re.compile(
    r"rais(?:ed|ing)|funding|revenue|valuation|series [a-e]\b|budget|bonus|allowance|stock|401|invest|turnover|customers|per diem|reimburs|donat|sign[- ]on",
    re.I,
)
_SITE_SUFFIX = re.compile(r"\s+[|–—·»-]\s+[^|–—·»]{2,60}$")
_ERROR_TITLE = re.compile(r"\b(?:404|not found|error|access denied|page unavailable)\b", re.I)


def extract_detail(
    doc: PageDocument, profile: SchemaProfile, base: str, skip: list[Node] | None = None
) -> RecordDraft | None:
    """`skip` holds elements that belong to a list on the same page; with a list present the evidence must be stronger."""
    if _declares_another_kind(doc, profile):
        return None
    dom = dom_of(doc)
    heading = main_heading(dom)
    title = heading.text(300) if heading else ""
    if _ERROR_TITLE.search(title) and len(title) < 60:
        return None
    reader = FactReader(profile, limit=2500, skip={id(node) for node in skip or ()})
    facts = [fact for fact in reader.read(dom.root) if fact.node.region <= SIDE]
    # Facts beside the page's main heading count for more than facts far below it.
    anchor = next((fact.order for fact in facts if heading and fact.node.within(heading)), 0)
    found: dict[str, Found] = {}
    for fp in profile.fields:
        best = _best_fact(profile, fp, facts, anchor, base)
        if best:
            found[fp.name] = best
    _title(profile, found, doc, title)
    _short_facts(profile, found, doc, title)
    _from_text(profile, found, dom, skip)
    _links_and_images(profile, found, facts, doc, dom, base)
    _company_from_meta(profile, found, doc)
    scores = {name: item.score for name, item in found.items()}
    confidence = judge(profile, scores, strict=True)
    if not confidence:
        return None
    if is_another_kind(profile, urlsplit(doc.url).path) and strong_fields(profile, scores) < 2:
        return None  # /jobs?page=2 has a heading and amounts, but it isn't a product
    labelled = sum(1 for fp in profile.fields if not fp.generic and scores.get(fp.name, 0) >= 0.75)
    if profile.specific and not labelled and len([fp for fp in profile.specific if fp.name in found]) < 3:
        return None  # a few typed values in running text don't make an "about us" page a record
    if skip and (labelled < 2 or len(found) < len(profile.fields) * 0.6):
        return None
    return RecordDraft(
        profile.spec.entity,
        {name: tidy(item.value) for name, item in found.items()},
        "detail_page",
        confidence,
        doc.url,
        True,
    )


_LD_TYPE = re.compile(r'"@type"\s*:\s*\[?\s*"([A-Za-z]{2,40})"')


def _declares_another_kind(doc: PageDocument, profile: SchemaProfile) -> bool:
    """The page's own JSON-LD says it is about, say, a job, when articles were asked for."""
    if profile.family is None:
        return False
    declared = declared_families(doc)
    about = declared - {"organization", "person", "review"}  # these come along with everything
    return (
        bool(about)
        and profile.family not in declared
        and not any(families_match(f, profile.family) for f in about)
    )


def declared_families(doc: PageDocument) -> set[str]:
    """The kinds of record that the page's own JSON-LD and microdata say it is about."""
    declared = {
        family
        for script in doc.fast.css('script[type="application/ld+json"]')[:20]
        for name in _LD_TYPE.findall((script.text() or "")[:200_000])
        if (family := FAMILY_OF_TYPE.get(name.lower()))
    }
    for node in doc.fast.css("[itemtype]")[:60]:  # microdata counts when it wraps the main heading
        name = (node.attributes.get("itemtype") or "").rstrip("/").rsplit("/", 1)[-1].lower()
        if name in FAMILY_OF_TYPE and node.css_first("h1") is not None:
            declared.add(FAMILY_OF_TYPE[name])
    return declared


def main_heading(dom: Dom) -> Node | None:
    """The h1 of the content, or the only h2 when a page has no h1."""
    first: Node | None = None
    seconds: list[Node] = []
    for node in dom.root.walk():
        if node.tag == "h1" and node.size:
            if node.region <= SIDE and node.linked < node.size * 0.9:
                return node
            first = first or node
        elif node.tag == "h2" and node.size and node.region == 0:
            seconds.append(node)
    return first or (seconds[0] if len(seconds) == 1 else None)


def _best_fact(
    profile: SchemaProfile, fp: FieldProfile, facts: list[Fact], anchor: int, base: str
) -> Found | None:
    ranked: list[tuple[float, int, Fact, float]] = []
    for fact in facts:
        if not allowed(fp, fact):
            continue
        clear = evidence(profile, fp, fact)
        if clear < 0.45 or (fp.concept == "price" and _is_struck(fact)):
            if not (fp.concept == "rating" and fact.attr == "rating"):
                continue
            clear = max(clear, 0.6)
        distance = max(0, fact.order - anchor)
        weight = clear - min(distance, 400) * 0.0004
        weight *= shape_factor(fp, fact)
        if fp.long:
            weight += min(len(fact.text), 1500) / 1500 * 0.12
        ranked.append((weight, -fact.order, fact, clear))
    ranked.sort(key=lambda item: (-item[0], -item[1]))
    for _, _, fact, clear in ranked[:25]:
        value = fit(fp, fact.text, base, labelled=True)
        if value in (None, "", []):
            continue
        if fp.concept == "title" and clear < 0.9:
            continue
        if fp.kind is FieldType.LIST and fact.label and len(fact.text) > 600:
            continue
        return Found(value, clear)
    return None


def _title(profile: SchemaProfile, found: dict[str, Found], doc: PageDocument, heading: str) -> None:
    """The main heading names the record. Class names such as "title" are too common on a whole page to beat it."""
    fp = profile.by_concept.get("title")
    if not fp:
        return
    if heading and (value := fit(fp, heading)):
        found[fp.name] = Found(value, 0.9)
        return
    for selector, score in (('meta[property="og:title"]', 0.7), ("title", 0.6)):
        node = doc.fast.css_first(selector)
        text = clean(
            (node.attributes.get("content") if selector != "title" else node.text()) if node else "", 300
        )
        if text and (value := fit(fp, _SITE_SUFFIX.sub("", text))):
            current = found.get(fp.name)
            if not current or current.score < 0.9:
                found[fp.name] = Found(value, score)
            return


_VERSION = re.compile(
    r"(?<![\w.])v?(\d+(?:\.\d+){1,3}(?:[.-]?(?:a|b|rc|alpha|beta|dev|post)\.?\d*)?)(?![\w.])", re.I
)


def _short_facts(profile: SchemaProfile, found: dict[str, Found], doc: PageDocument, heading: str) -> None:
    """Things that a page says outside its body: a summary in its description, a version in its heading."""
    for fp in profile.fields:
        word = fp.words[-1]
        if word in ("summary", "tagline", "teaser") and (
            fp.name not in found or len(str(found[fp.name].value)) > 400
        ):
            for selector in ('meta[name="description"]', 'meta[property="og:description"]'):
                node = doc.fast.css_first(selector)
                text = clean(node.attributes.get("content") if node else "", 1000)
                if len(text) > 20:
                    found[fp.name] = Found(text, 0.75)
                    break
        elif (
            word == "version"
            and (fp.name not in found or found[fp.name].score < 0.85)
            and (match := _VERSION.search(heading))
        ):
            found[fp.name] = Found(match.group(1), 0.85)


def _from_text(profile: SchemaProfile, found: dict[str, Found], dom: Dom, skip: list[Node] | None) -> None:
    """Salary and experience that appear only in sentences, and contact details anywhere in the content."""
    wanted = [
        fp
        for fp in profile.fields
        if fp.name not in found or (fp.concept == "experience" and found[fp.name].score < 0.6)
    ]
    if not any(fp.concept in ("salary", "experience", "email", "phone", "employment_type") for fp in wanted):
        return
    text = main_text(dom, skip)
    for fp in wanted:
        if fp.ident.rest or fp.ident.owner:
            continue
        value: Any = None
        score = 0.65
        if fp.concept == "salary":
            value = find_salary(text)
        elif fp.concept == "experience":
            value = values.find_experience(text)
        elif fp.kind is FieldType.EMAIL:
            value, score = values.find_email(text), 0.6
        elif fp.kind is FieldType.PHONE:
            value, score = values.find_phone(text), 0.5
        elif fp.concept == "employment_type":
            value = next((line for line in text.split("\n")[:80] if values.is_employment_type(line)), None)
        if value:
            found[fp.name] = Found(value, score)


def main_text(dom: Dom, skip: list[Node] | None = None, limit: int = 60_000) -> str:
    """Text of the content region, one line per block."""
    skipped = {id(node) for node in skip or ()}
    out: list[str] = []
    budget = limit
    stack: list[Node | str] = [dom.root]
    while stack and budget > 0:
        item = stack.pop()
        if isinstance(item, str):
            out.append(item)
            budget -= len(item)
            continue
        if item.region > SIDE or id(item) in skipped:
            continue
        if not item.inline or item.tag == "br":
            out.append("\n")
            stack.append("\n")
        stack.extend(reversed(item.parts))
    return re.sub(r"\s*\n\s*", "\n", re.sub(r"[^\S\n]+", " ", "".join(out))).strip()


def find_salary(text: str) -> str | None:
    """The amount in a job text that is the pay: near a pay word or with a pay period, never funding or bonuses."""
    best: tuple[float, str] | None = None
    for count, money in enumerate(values.iter_money(text)):
        if count >= 200:
            break
        before = re.split(r"[.!?\n]\s", text[max(0, money.start - 80) : money.start])[-1]
        after = re.split(r"[.!?\n]\s", text[money.end : money.end + 40])[0]
        if _NOT_SALARY.search(before[-45:]) or _NOT_SALARY.search(after[:25]):
            continue
        score = 0.0
        if _SALARY_CONTEXT.search(before) or _SALARY_CONTEXT.search(after):
            score += 1.0
        if money.period in ("year", "month", "hour", "week", "day"):
            score += 0.8
        if money.high > money.low:
            score += 0.5
        plausible = 10_000 <= money.high <= 2_000_000 or (
            money.period in ("hour", "day", "week", "month") and money.high >= 5
        )
        if score >= 1.0 and plausible and (best is None or score > best[0]):
            best = (score, values.money_display(text, money))
    return best[1] if best else None


def _links_and_images(
    profile: SchemaProfile, found: dict[str, Found], facts: list[Fact], doc: PageDocument, dom: Dom, base: str
) -> None:
    apply = profile.by_concept.get("application_url")
    if apply and (apply.name not in found or found[apply.name].score < 0.9):
        for fact in facts:
            if (
                fact.attr == "href"
                and _APPLY.search(fact.link_text)
                and len(fact.link_text) < 60
                and (link := absolute_url(fact.text, base))
            ):
                found[apply.name] = Found(link, 0.92)
                break
    url = profile.by_concept.get("url")
    if url:
        found[url.name] = Found(canonical_url(doc) or doc.url, 0.9)
    image = profile.by_concept.get("image")
    if image and not image.ident.owner and image.name not in found:
        node = doc.fast.css_first('meta[property="og:image"]')
        source = node.attributes.get("content") if node else None
        score = 0.75
        if not source:
            pictures = [
                n
                for n in dom.root.walk()
                if n.tag == "img"
                and n.region == 0
                and not re.search(r"icon|logo|avatar|sprite", f"{n.klass} {n.get('src')}", re.I)
            ]
            source, score = (image_source(pictures[0]) if pictures else None), 0.6
        if source and (link := absolute_url(source, base)):
            found[image.name] = Found(link, score)
    description = profile.by_concept.get("description")
    if description and description.name not in found:
        node = doc.fast.css_first('meta[property="og:description"], meta[name="description"]')
        text = clean(node.attributes.get("content"), 5000) if node else ""
        if len(text) >= 40:
            found[description.name] = Found(text, 0.6)
    for fp in profile.fields:  # typed values near the heading: a date or place printed without a label
        if fp.name in found or fp.concept not in ("price", "date_posted", "location", "date", "rating"):
            continue
        hits = [
            fact
            for fact in facts[:120]
            if allowed(fp, fact)
            and not fact.label
            and not fact.composite
            and fact.attr in ("", "datetime")
            and typed(fp, fact.text)
            and not _is_struck(fact)
        ]
        if (hits and len({fact.text for fact in hits}) == 1) or (
            hits and fp.concept in ("date_posted", "date") and hits[0].attr == "datetime"
        ):
            value = fit(fp, hits[0].text, base)
            if value:
                found[fp.name] = Found(value, 0.55)


def _company_from_meta(profile: SchemaProfile, found: dict[str, Found], doc: PageDocument) -> None:
    """ "Backend Engineer at Acme" in the page title names the employer."""
    fp = profile.by_concept.get("company")
    title = profile.by_concept.get("title")
    if (
        not fp
        or fp.name in found
        or fp.ident.owner
        or profile.family != "job"
        or not title
        or title.name not in found
    ):
        return
    node = doc.fast.css_first("title")
    text = clean(node.text() if node else "", 300)
    name = str(found[title.name].value)
    match = re.match(
        re.escape(name[:120]) + r"\s+(?:at|@|bei|chez)\s+([^|–—·,(]{2,60}?)\s*(?:[|–—·,(]|\s-\s|$)", text
    )
    if match and (value := fit(fp, match[1])):
        found[fp.name] = Found(value, 0.7)


def canonical_url(doc: PageDocument) -> str | None:
    """The page's canonical address when it is on the same site."""
    node = doc.fast.css_first('link[rel="canonical"]')
    link = absolute_url(node.attributes.get("href"), doc.url) if node else None
    return link if link and same_site(link, doc.url) else None


def same_site(left: str, right: str) -> bool:
    from omniscrape.net.urls import registrable_domain

    return registrable_domain(left) == registrable_domain(right)
