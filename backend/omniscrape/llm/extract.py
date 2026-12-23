"""Extraction with a language model, at a cost of about one call per page template instead of one per page.

1. The model sees a pruned skeleton of a page and names CSS selectors. They run locally, and only selectors that produce
   sensible, varied values are kept and reused for every page with the same template.
2. When that doesn't work for a template, the model reads the page text and copies values out. Each value must be found on
   the page, or it is dropped and counted.

Pages are untrusted. A page can make the model say anything, so nothing depends on the model behaving: its answers can only
become selectors that are tested here or values that are already on the page, for the fields that were asked for.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import parse_qsl, urlsplit

from lxml.html import HtmlElement

from omniscrape.config import Settings
from omniscrape.contracts import FieldSpec, PageDocument, RecordDraft, SchemaSpec
from omniscrape.enums import FieldType
from omniscrape.errors import LLMError
from omniscrape.llm.base import LLMConfigError, LLMProvider
from omniscrape.llm.grounding import PageEvidence
from omniscrape.llm.page import (
    UNTRUSTED_NOTE,
    base_url,
    body_of,
    data_block,
    page_text,
    skeleton,
    split_text,
    squash,
    text_of,
)
from omniscrape.llm.selectors import PageRules, main_field, make_rule, verify
from omniscrape.logging import get_logger

log = get_logger(__name__)

_SELECTOR_SYSTEM = f"""You locate data in web pages. You get the outline of one page and a description of the records to find.
Answer with selectors that a program will run on this page and on other pages with the same layout.

- page_kind: "list" when the page shows several of these records, "detail" when it is about one of them, "none" when it has none.
- item_selector: for a list, a CSS selector that matches the element around each single record, once per record. Otherwise null.
- fields: for each field a CSS selector relative to that element (relative to the page for a detail page) and the attribute to
  read, or null as attribute to read the text. Use null as selector when the page doesn't show the field.
- Prefer stable class names, itemprop and element names. Don't use positions such as :nth-child unless nothing else works.

{UNTRUSTED_NOTE}"""

_TEXT_SYSTEM = f"""You copy records out of web pages. You get the text of one page and a description of the records to find.

- Return one entry per record. Return an empty list when the page has none.
- Copy values exactly as they are written on the page. Don't translate, convert, summarize or complete them.
- Use null for anything the page doesn't state. Never guess.
- Web addresses are shown in angle brackets after a link's text. Copy them in full.

{UNTRUSTED_NOTE}"""

_PROMPT_OVERHEAD = 200
_CHUNK_CHARS = 16_000
_MAX_CHUNKS = 4
_MIN_ROOM = 1500
_SAME_PATTERN, _SAME_HOST = 0.6, 0.85  # shape similarity needed to share a template
_MAX_LEARNING = 5  # model calls spent on finding selectors per URL pattern
_MAX_TEMPLATES = 200
_FAILURES_BEFORE_PAUSE = 3
_PAUSE_SECONDS = 120.0


@dataclass(slots=True)
class ExtractStats:
    pages: int = 0
    calls: int = 0
    cache_hits: int = 0  # pages answered without a call
    rejected_selectors: int = 0
    ungrounded_values: int = 0  # returned by the model but not on the page
    ungrounded_records: int = 0
    skipped_chars: int = 0  # text of very long pages that was not sent
    errors: int = 0


@dataclass(slots=True)
class _Template:
    pattern: str
    shape: frozenset[int]
    kind: Literal["selectors", "text", "none"]
    rules: PageRules | None = None
    votes: int = 1


@dataclass(slots=True)
class _Page:
    host: str
    pattern: str
    shape: frozenset[int]
    key: tuple[str, str] = field(default=("", ""))  # host and schema


class LLMExtractor:
    """One per bot process. `take_call` returns False once the job's model calls are used up.

    `extract` doesn't raise when the model fails: it returns what it has, keeps the reason in `last_error`, and pauses after
    repeated failures so that a dead model server doesn't slow the crawl down.
    """

    def __init__(
        self, provider: LLMProvider, settings: Settings, *, take_call: Callable[[], Awaitable[bool]]
    ):
        self._provider = provider
        self._limit = settings.llm_max_input_chars
        self._take_call = take_call
        provider.repair_gate = self._take
        self._templates: dict[tuple[str, str], list[_Template]] = defaultdict(list)
        self._learning: dict[tuple[str, str, str], int] = defaultdict(int)
        self._locks: dict[tuple[str, str], asyncio.Lock] = defaultdict(asyncio.Lock)
        self._failures = 0
        self._paused_until = 0.0
        self.exhausted = False
        self.last_error: LLMError | None = None
        self.stats = ExtractStats()

    async def extract(self, doc: PageDocument, schema: SchemaSpec) -> list[RecordDraft]:
        self.stats.pages += 1
        try:
            page = await asyncio.to_thread(_describe, doc, schema)
            records = await self._from_cache(page, doc, schema)
            if records is not None:
                self.stats.cache_hits += 1
                return records
            if not self._available():
                return []
            # Similar pages wait here for the first one, then find its answer in the cache.
            async with self._locks[page.key]:
                records = await self._from_cache(page, doc, schema)
                if records is not None:
                    self.stats.cache_hits += 1
                    return records
                if not self._reads_text(page):
                    return await self._learn(page, doc, schema)
            return await self._from_text(doc, schema)
        except LLMError as exc:
            self._note_failure(exc)
            return []

    # ------------------------------------------------------------------ cache

    def _matching(self, page: _Page) -> list[_Template]:
        """Templates this page could be built from, most similar first."""
        scored = []
        for template in self._templates[page.key]:
            union = len(template.shape | page.shape) or 1
            score = len(template.shape & page.shape) / union
            if score >= (_SAME_PATTERN if template.pattern == page.pattern else _SAME_HOST):
                scored.append((score, template))
        return [t for _, t in sorted(scored, key=lambda pair: -pair[0])]

    async def _from_cache(
        self, page: _Page, doc: PageDocument, schema: SchemaSpec
    ) -> list[RecordDraft] | None:
        """Records without a model call, or None when this page needs one."""
        matching = self._matching(page)
        for template in matching:
            if template.rules and (rows := await asyncio.to_thread(template.rules.run, doc)):
                return self._drafts(rows, template.rules, doc, schema)
        if any(t.kind == "none" and t.votes >= 2 for t in matching):
            return []
        if self._learning[(*page.key, page.pattern)] >= _MAX_LEARNING and not self._reads_text(page):
            return []
        return None

    def _reads_text(self, page: _Page) -> bool:
        return any(t.kind == "text" and t.votes >= 2 for t in self._matching(page))

    def _remember(
        self, page: _Page, kind: Literal["selectors", "text", "none"], rules: PageRules | None = None
    ) -> None:
        for template in self._matching(page):
            if template.kind == kind and rules is None:
                template.votes += 1
                return
        known = self._templates[page.key]
        known.append(_Template(page.pattern, page.shape, kind, rules))
        del known[:-_MAX_TEMPLATES]

    # ------------------------------------------------------------------ way 1: selectors

    async def _learn(self, page: _Page, doc: PageDocument, schema: SchemaSpec) -> list[RecordDraft]:
        task = _describe_task(schema, with_attributes=True)
        answer_schema = _selector_schema(schema)
        room = self._room(_SELECTOR_SYSTEM, task, answer_schema)
        outline = await asyncio.to_thread(skeleton, doc, room)
        answer = await self._ask(
            _SELECTOR_SYSTEM, f"{task}\n\nPage outline:\n{data_block(f'{doc.url}\n{outline}')}", answer_schema
        )
        if answer is None:
            return []
        self._learning[(*page.key, page.pattern)] += 1
        if answer["page_kind"] == "none":
            self._remember(page, "none")
            return []
        rules, rejected = await asyncio.to_thread(verify, _to_rules(answer, schema), doc, schema)
        self.stats.rejected_selectors += rejected
        if rules is not None and (rows := await asyncio.to_thread(rules.run, doc)):
            self._remember(page, "selectors", rules)
            log.info(
                "selectors_learned",
                host=page.host,
                pattern=page.pattern,
                fields=len(rules.fields),
                records=len(rows),
            )
            return self._drafts(rows, rules, doc, schema)
        # The page has records but the selectors don't hold up. A second failure settles it for this template.
        self._remember(page, "text")
        return await self._from_text(doc, schema)

    def _drafts(
        self, rows: list[dict[str, Any]], rules: PageRules, doc: PageDocument, schema: SchemaSpec
    ) -> list[RecordDraft]:
        detail = rules.item is None
        return [
            RecordDraft(
                schema.entity,
                row,
                "llm_selectors",
                round(0.5 + 0.35 * len(row) / len(schema.fields), 2),
                doc.url,
                detail,
            )
            for row in rows
        ]

    # ------------------------------------------------------------------ way 2: page text

    async def _from_text(self, doc: PageDocument, schema: SchemaSpec) -> list[RecordDraft]:
        task = _describe_task(schema, with_attributes=False)
        answer_schema = _record_schema(schema)
        text = await asyncio.to_thread(page_text, doc)
        size = min(_CHUNK_CHARS, self._room(_TEXT_SYSTEM, task, answer_schema))
        chunks = split_text(text, size)
        self.stats.skipped_chars += sum(len(c) for c in chunks[_MAX_CHUNKS:])
        base = await asyncio.to_thread(base_url, doc)
        records: dict[str, RecordDraft] = {}
        for index, chunk in enumerate(chunks[:_MAX_CHUNKS]):
            part = f" (part {index + 1} of {len(chunks)})" if len(chunks) > 1 else ""
            try:
                answer = await self._ask(
                    _TEXT_SYSTEM,
                    f"{task}\n\nPage text{part}:\n{data_block(f'{doc.url}\n{chunk}')}",
                    answer_schema,
                )
            except LLMError as exc:
                if not records:
                    raise
                self._note_failure(exc)
                break
            if answer is None:
                break
            for draft in self._grounded(answer["records"], PageEvidence(chunk, base), doc, schema):
                records.setdefault(repr(sorted(draft.data.items(), key=lambda item: item[0])), draft)
        found = list(records.values())
        if len(found) == 1:
            found[0].is_detail = await asyncio.to_thread(_is_about, doc, found[0], schema)
        return found

    def _grounded(
        self, rows: list[dict[str, Any]], evidence: PageEvidence, doc: PageDocument, schema: SchemaSpec
    ) -> list[RecordDraft]:
        """Records made only of values the page contains."""
        main = main_field(schema.fields)
        drafts = []
        for row in rows:
            data: dict[str, Any] = {}
            returned = 0
            for spec in schema.fields:
                raw = row.get(spec.name)
                values = [
                    str(v)
                    for v in (raw if isinstance(raw, list) else [raw])
                    if v is not None and str(v).strip()
                ]
                kept = [found for value in values if (found := evidence.ground(value, spec.type))]
                returned += len(values)
                self.stats.ungrounded_values += len(values) - len(kept)
                if kept:
                    data[spec.name] = kept if spec.type is FieldType.LIST else kept[0]
            if not data or (main and main.name not in data and row.get(main.name)):
                self.stats.ungrounded_records += bool(returned)  # an invented name makes the rest worthless
                continue
            share = sum(len(v) if isinstance(v, list) else 1 for v in data.values()) / returned
            drafts.append(RecordDraft(schema.entity, data, "llm", round(0.3 + 0.35 * share, 2), doc.url))
        return drafts

    # ------------------------------------------------------------------ calls

    async def _ask(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any] | None:
        """The model's answer, or None when the budget is used up."""
        if not await self._take():
            return None
        answer = await self._provider.complete_json(system=system, prompt=prompt, schema=schema)
        self._failures = 0
        return answer

    async def _take(self) -> bool:
        if self.exhausted or not await self._take_call():
            if not self.exhausted:
                log.info("model_budget_used", calls=self.stats.calls)
            self.exhausted = True
            return False
        self.stats.calls += 1
        return True

    def _available(self) -> bool:
        return not self.exhausted and time.monotonic() >= self._paused_until

    def _note_failure(self, error: LLMError) -> None:
        self.stats.errors += 1
        self.last_error = error
        self._failures += 1
        if isinstance(error, LLMConfigError):
            self._paused_until = float("inf")
        elif self._failures >= _FAILURES_BEFORE_PAUSE:
            self._paused_until = time.monotonic() + _PAUSE_SECONDS
            self._failures = 0
        log.warning(
            "model_extraction_failed", reason=error.message, paused=self._paused_until > time.monotonic()
        )

    def _room(self, system: str, task: str, schema: dict[str, Any]) -> int:
        """Characters left for page content once everything else in the request is counted."""
        used = len(system) + len(task) + len(str(schema)) + _PROMPT_OVERHEAD
        return max(_MIN_ROOM, self._limit - used)


# --------------------------------------------------------------------------- page identity


def _describe(doc: PageDocument, schema: SchemaSpec) -> _Page:
    host = (urlsplit(doc.url).hostname or "").lower()
    digest = hashlib.blake2b(schema.model_dump_json().encode(), digest_size=8).hexdigest()
    return _Page(host, url_pattern(doc.url), _shape(body_of(doc)), (host, digest))


def url_pattern(url: str) -> str:
    """The address with ids and slugs replaced, so /jobs/12?page=3 and /jobs/98?page=1 are the same: /jobs/*?page"""
    parts = urlsplit(url)
    segments = []
    for segment in parts.path.split("/"):
        variable = (
            any(c.isdigit() for c in segment)
            or segment.count("-") + segment.count("_") >= 2
            or len(segment) > 24
        )
        segments.append("*" if variable else segment.lower())
    keys = sorted({key for key, _ in parse_qsl(parts.query, keep_blank_values=True)})
    return "/".join(segments).rstrip("/") + (f"?{'&'.join(keys)}" if keys else "")


def _shape(body: HtmlElement) -> frozenset[int]:
    """Which element types sit inside which. Unlike a single hash, it survives an optional badge or a longer list."""
    names: dict[HtmlElement, str] = {}
    pairs: set[int] = set()
    for count, node in enumerate(body.iter("*")):
        if count > 6000:
            break
        classes = " ".join(sorted(re.sub(r"\d+", "#", node.get("class") or "").split())[:3])
        names[node] = name = f"{node.tag}.{classes}"
        pairs.add(hash((names.get(node.getparent(), ""), name)))
    return frozenset(pairs)


def _is_about(doc: PageDocument, draft: RecordDraft, schema: SchemaSpec) -> bool:
    main = main_field(schema.fields) or schema.fields[0]
    name = str(draft.data.get(main.name, "")).casefold()
    headings = [text_of(h) for h in doc.tree.iter("h1")] + [squash(doc.tree.findtext(".//title") or "")]
    return bool(name) and any(name in heading.casefold() for heading in headings)


# --------------------------------------------------------------------------- prompts


_TYPE_NOTES = {
    FieldType.URL: "web address",
    FieldType.IMAGE: "image address",
    FieldType.CURRENCY: "amount of money with its currency",
    FieldType.NUMBER: "number",
    FieldType.DATE: "date",
    FieldType.EMAIL: "email address",
    FieldType.PHONE: "phone number",
    FieldType.LIST: "every value, as a list",
    FieldType.BOOLEAN: "the words on the page that answer this",
}


def _describe_task(schema: SchemaSpec, *, with_attributes: bool) -> str:
    entity = schema.entity.replace("_", " ")
    lines = [
        f"Records to find: {entity}" + (f" ({squash(schema.description)})" if schema.description else ""),
        "Fields:",
    ]
    for spec in schema.fields:
        notes = [note for note in (_TYPE_NOTES.get(spec.type), squash(spec.description)) if note]
        if with_attributes and spec.type is FieldType.URL:
            notes.append("read href")
        lines.append(f"- {spec.name}" + (f": {', '.join(notes)}" if notes else ""))
    return "\n".join(lines)


def _object(properties: dict[str, Any], *, nullable: bool = False) -> dict[str, Any]:
    kind: Any = ["object", "null"] if nullable else "object"
    return {
        "type": kind,
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


_NULLABLE_TEXT = {"type": ["string", "null"]}


def _selector_schema(schema: SchemaSpec) -> dict[str, Any]:
    rule = _object({"selector": _NULLABLE_TEXT, "attribute": _NULLABLE_TEXT}, nullable=True)
    return _object(
        {
            "page_kind": {"type": "string", "enum": ["list", "detail", "none"]},
            "item_selector": _NULLABLE_TEXT,
            "fields": _object({spec.name: rule for spec in schema.fields}),
        }
    )


def _record_schema(schema: SchemaSpec) -> dict[str, Any]:
    def value(spec: FieldSpec) -> dict[str, Any]:
        return (
            {"type": ["array", "null"], "items": {"type": "string"}}
            if spec.type is FieldType.LIST
            else _NULLABLE_TEXT
        )

    return _object(
        {"records": {"type": "array", "items": _object({spec.name: value(spec) for spec in schema.fields})}}
    )


def _to_rules(answer: dict[str, Any], schema: SchemaSpec) -> PageRules:
    """The model's selectors as rules. Selectors a person set in the schema take their place where given."""
    item = (schema.item_selector or answer["item_selector"]) if answer["page_kind"] == "list" else None
    fields = []
    for spec in schema.fields:
        suggested = answer["fields"].get(spec.name) or {}
        if spec.selector:
            rule = make_rule(spec, spec.selector, spec.attribute)
        else:
            rule = make_rule(spec, suggested.get("selector"), suggested.get("attribute"))
        if rule:
            fields.append(rule)
    return PageRules((item or "").strip() or None, fields)
