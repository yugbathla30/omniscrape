"""Plans a job from the instructions alone, without a model."""

from __future__ import annotations

from omniscrape.contracts import (
    DataType,
    ExtractionPlan,
    FieldSpec,
    JobConfig,
    PageDocument,
    SchemaSpec,
    SiteProfile,
)
from omniscrape.enums import FieldType
from omniscrape.planner.assemble import Draft, assemble, entity_on_page, has_trait
from omniscrape.planner.limits import settings_in
from omniscrape.planner.parser import Request, Wanted, parse_instruction, resolve_noun
from omniscrape.planner.vocabulary import (
    ALIASES,
    DOCUMENT_COVERED,
    ENTITY_BY_NAME,
    KIND_HINTS,
    MEDIA_COVERED,
    NAME_WORDS,
    TABLES_COVERED,
    Entity,
    infer_type,
    join_words,
    plural,
    readable,
    singular,
    slug,
)

MAX_FIELDS = 40
_PLACE_FIELDS = frozenset(
    (
        "location",
        "address",
        "city",
        "country",
        "region",
        "state",
        "venue",
        "office",
        "place",
        "neighborhood",
        "district",
    )
)
_TEXT_FIELDS = frozenset(
    (
        "text",
        "body",
        "content",
        "review_text",
        "review_body",
        "review_content",
        "comment_text",
        "comment",
        "review",
        "message",
        "quote",
        "quote_text",
    )
)
_COMMENT_FIELDS = frozenset(
    (
        "comments",
        "reviews",
        "comment",
        "review",
        "customer_reviews",
        "user_reviews",
        "customer_review",
        "user_comments",
        "testimonials",
        "replies",
    )
)
# "company name" names the company, not the job.
_OTHER_NAMES = frozenset(
    (
        "company",
        "author",
        "seller",
        "brand",
        "vendor",
        "supplier",
        "file",
        "user",
        "contact",
        "manufacturer",
        "artist",
        "publisher",
        "category",
        "city",
        "country",
        "store",
        "shop",
        "site",
        "website",
        "page",
        "reviewer",
        "employer",
        "organizer",
        "instructor",
        "team",
        "agent",
        "owner",
        "job",
    )
)
_PAGE_FIELDS = {
    "page_title": FieldSpec(name="page_title", selector="title", required=True, identity=True),
    "meta_description": FieldSpec(name="meta_description", selector='meta[name="description"]', attribute="content"),
    "meta_keywords": FieldSpec(name="meta_keywords", selector='meta[name="keywords"]', attribute="content"),
    "canonical_url": FieldSpec(name="canonical_url", type=FieldType.URL, selector='link[rel="canonical"]', attribute="href", identity=True),
    "url": FieldSpec(name="url", type=FieldType.URL, selector='link[rel="canonical"]', attribute="href", identity=True),
    "h1": FieldSpec(name="h1", selector="h1"),
    "heading": FieldSpec(name="heading", selector="h1"),
    "headings": FieldSpec(name="headings", type=FieldType.LIST, selector="h1, h2, h3"),
}  # fmt: skip


def plan_with_rules(
    instruction: str,
    config: JobConfig,
    profile: SiteProfile | None = None,
    sample: PageDocument | None = None,
) -> ExtractionPlan:
    return assemble(
        draft_from_instruction(instruction, config, profile, sample), config, profile, planner="rules"
    )


def draft_from_instruction(
    instruction: str, config: JobConfig, profile: SiteProfile | None, sample: PageDocument | None = None
) -> Draft:
    request = parse_instruction(instruction) if instruction.strip() else Request()
    draft = Draft(needs_browser=request.needs_browser)
    if request.understood and not request.everything:
        _specific(request, draft)
    else:
        _general(request, draft, profile, sample)
        if instruction.strip() and not request.understood and config.extraction_schema is None:
            draft.warnings.append(
                'The built-in rules found nothing they recognize in the instructions, so general content is collected. Name what you want in English, for example "title, price and link of every product".'
            )
    draft.hints = [*request.hints, *draft.hints]
    draft.warnings += request_warnings(request, config)
    return draft


# --------------------------------------------------------------------------- what to collect


def _general(
    request: Request, draft: Draft, profile: SiteProfile | None, sample: PageDocument | None
) -> None:
    """No particular wish: everything a site like this usually has."""
    draft.general = True
    draft.data_types = ["articles", "tables"]
    if profile is None or request.everything or has_trait(profile, "structured_data"):
        draft.data_types.append("structured")
    if (
        has_trait(profile, "documents")
        or (profile and profile.document_links)
        or (profile is None and request.everything)
    ):
        draft.data_types.append("documents")
    if has_trait(profile, "api_backed") or (profile and profile.api_endpoints):
        draft.data_types.append("api")
    if request.everything:
        draft.data_types += ["comments", "media"]
    if (name := entity_on_page(sample)) and name not in request.excluded:
        entity = ENTITY_BY_NAME[name]
        draft.schema = _schema(name, entity, _default_fields(entity, request))
        draft.hints += entity_hints(name)
    draft.data_types = [t for t in draft.data_types if t not in request.excluded]


def _specific(request: Request, draft: Draft) -> None:
    kinds: list[DataType] = list(request.kinds)
    fields = list(request.fields)
    entity = ENTITY_BY_NAME.get(request.entity or "")
    name = request.entity or ("item" if fields else None)

    request.topics = [
        t for t in request.topics if name is None or resolve_noun(t).entity != name
    ]  # "dishes on the menu"

    # Comments and reviews have an extractor that keeps each one separate, which beats one field with all of them.
    if name not in ("review", "comment") and any(f.name in _COMMENT_FIELDS for f in fields):
        fields = [f for f in fields if f.name not in _COMMENT_FIELDS]
        kinds.append("comments")
    for other in request.other_entities:
        if (known := ENTITY_BY_NAME.get(other)) and known.data_type:
            kinds.append(known.data_type)
    if entity and entity.data_type:
        kinds.append(entity.data_type)

    if name and (fields or not (entity and entity.data_type)):
        if not fields and name in ("page", "contact", "link"):
            fields = _default_fields(entity, request) if entity else []
        elif not fields:
            fields = _default_fields(entity, request)
            draft.warnings.append(
                f"No fields were named, so the usual ones for {plural(readable(name))} are used. Change them if you need others."
            )
        _add_filter_fields(request, fields, entity)
        draft.schema = _schema(name, entity, fields)
        draft.optional = {f.name for f in fields if f.optional}
        draft.hints += entity_hints(name)
    elif name:
        draft.hints += entity_hints(name)

    topics = list(request.topics)
    if request.kind_fields and draft.schema is None:
        draft.schema = _schema_for_kind(request, draft)
    for kind in kinds:
        draft.hints += KIND_HINTS.get(kind, ())
    draft.hints = [*_topic_words(topics), *draft.hints]
    draft.data_types = list(dict.fromkeys([*(["custom"] if draft.schema else []), *kinds]))


def _default_fields(entity: Entity | None, request: Request) -> list[Wanted]:
    names = entity.fields if entity else ("name", "description", "url")
    return [Wanted(name, infer_type(name)) for name in names if name not in request.excluded]


def _schema_for_kind(request: Request, draft: Draft) -> SchemaSpec | None:
    """Fields asked of images, documents or tables that their own extractor doesn't return."""
    fields = request.kind_fields
    kind = request.kinds[0]
    if kind == "tables" and all(f.name in TABLES_COVERED for f in fields):
        return None
    if kind == "media":
        missing = [f for f in fields if f.name not in MEDIA_COVERED]
        if not missing:
            return None
        if request.kind_word in ("video", "audio", "clip", "podcast audio", "sound file"):
            return _schema(
                "video_entry" if request.kind_word in ("video", "clip") else "audio_entry",
                None,
                fields,
                add_name=False,
            )
        return _schema(
            "photo",
            None,
            [Wanted("image", FieldType.IMAGE, required=True), *(f for f in fields if f.name != "image")],
        )
    if kind == "documents":
        if missing := [readable(f.name) for f in fields if f.name not in DOCUMENT_COVERED]:
            draft.warnings.append(
                f"Documents come with their title, author, dates, text and tables. There is no separate value for {join_words(missing)}, so look for it in the text."
            )
        return None
    subject = "item"
    if request.topics and kind == "tables":  # "a table of companies with rank and revenue" lists companies
        subject = slug(singular(request.topics.pop(0).split()[-1]))
    return _schema(subject, ENTITY_BY_NAME.get(subject), fields, add_name=False)


def _add_filter_fields(request: Request, fields: list[Wanted], entity: Entity | None) -> None:
    """A place, price or date someone wants to filter by has to be in the records."""
    note = "Added so you can filter by it"
    kinds = {f.kind for f in request.filters}
    if "place" in kinds and not any(
        f.name in _PLACE_FIELDS or f.name.endswith(("_location", "_city", "_address")) for f in fields
    ):
        fields.append(Wanted((entity and entity.place) or "location", FieldType.TEXT, description=note))
    if "money" in kinds and not any(f.type is FieldType.CURRENCY for f in fields):
        fields.append(Wanted((entity and entity.money) or "price", FieldType.CURRENCY, description=note))
    if "date" in kinds and not any(f.type is FieldType.DATE for f in fields):
        name = (entity and entity.date) or "date"
        fields.append(Wanted(name, infer_type(name), description=note))


# --------------------------------------------------------------------------- schema


# A code tells records apart as well as a name does.
_CODE_FIELDS = frozenset(
    ["symbol", "ticker", "isin", "cusip", "cik", "sku", "asin", "gtin", "ean", "doi", "id"]
)


def _schema(name: str, entity: Entity | None, fields: list[Wanted], *, add_name: bool = True) -> SchemaSpec:
    if name == "page":
        chosen = [
            _PAGE_FIELDS[f.name].model_copy()
            if f.name in _PAGE_FIELDS
            else FieldSpec(name=f.name, type=f.type)
            for f in fields
        ]
        if not any(spec.identity for spec in chosen):
            chosen[0].identity = True
        return SchemaSpec(
            entity="page", description="One record per page", item_selector="html", fields=chosen[:MAX_FIELDS]
        )
    fields = asked = fields[:MAX_FIELDS]
    main = _main_field(fields, name, entity) or next((f for f in fields if f.name in _CODE_FIELDS), None)
    if main is None and add_name and (added := _missing_name(name, entity)):
        main = Wanted(added, infer_type(added), description="Added so each record can be told apart")
        fields = [main, *fields[: MAX_FIELDS - 1]]
    specs = []
    for wanted in fields:
        identity = wanted is main or any(
            _same(wanted, key, entity) for key in (entity.identity if entity else ())
        )
        # Nobody asked for an added name, and a contact may have only a phone number, so these stay optional.
        required = wanted.required or (
            wanted is main and wanted in asked and not wanted.optional and name != "contact"
        )
        specs.append(
            FieldSpec(
                name=wanted.name,
                type=wanted.type,
                description=wanted.description[:500],
                required=required,
                identity=identity,
            )
        )
    if not any(spec.identity for spec in specs):
        specs[0].identity = True
    return SchemaSpec(entity=name, fields=specs)


def _main_field(fields: list[Wanted], name: str, entity: Entity | None) -> Wanted | None:
    """The field that says which record this is, such as the title."""
    own = {name, name.split("_")[0], *(slug(p) for p in (entity.phrases if entity else ()))}
    if (
        entity
        and entity.identity[0] not in NAME_WORDS
        and entity.identity[0].rpartition("_")[2] not in NAME_WORDS
    ):
        keys = entity.identity if name == "contact" else entity.identity[:1]
        return next((f for key in keys for f in fields if _same(f, key, entity)), None)
    if name == "job_opening" and (role := next((f for f in fields if f.name in ("role", "position")), None)):
        return (
            role
            if not any(f.name in ("title", "job_title") for f in fields)
            else next(f for f in fields if f.name in ("title", "job_title"))
        )
    for exact in (True, False):
        for wanted in fields:
            prefix, _, last = wanted.name.rpartition("_")
            if last in NAME_WORDS and (
                (exact and (not prefix or prefix in own)) or (not exact and prefix not in _OTHER_NAMES)
            ):
                return wanted
    return None


def _missing_name(name: str, entity: Entity | None) -> str | None:
    if name in ("item", "photo"):
        return None
    if entity is None:
        return "name"
    return None if name == "contact" else entity.identity[0]


def _same(wanted: Wanted, key: str, entity: Entity | None) -> bool:
    if wanted.name in (key, f"{key}_name") or ALIASES.get(wanted.name) == key:
        return True
    if key == "text":
        return wanted.name in _TEXT_FIELDS
    if key in ("location", "address"):
        return wanted.name in _PLACE_FIELDS
    if entity and key == entity.date and key.endswith("date"):
        return wanted.name in ("date", "event_date", "start_time") or (
            wanted.type is FieldType.DATE and wanted.name.startswith(key.split("_")[0])
        )
    return False


# --------------------------------------------------------------------------- hints and warnings


def entity_hints(name: str) -> list[str]:
    """Words that make an address more likely to lead to these records."""
    entity = ENTITY_BY_NAME.get(name)
    if entity:
        return list(entity.hints)
    label = readable(name)
    return list(dict.fromkeys([label, plural(label), *label.split(), plural(label).split()[-1]]))


def _topic_words(topics: list[str]) -> list[str]:
    words = [
        w
        for topic in topics
        for w in topic.lower().split()
        if len(w) > 2 and w not in ("and", "for", "the", "with")
    ]
    return words + [topic for topic in topics if 1 < len(topic.split()) <= 3]


def request_warnings(request: Request, config: JobConfig) -> list[str]:
    """What was asked for but won't happen during the crawl, and what to do instead."""
    warnings = []
    conditions = [
        *request.topics,
        *(f.text for f in request.filters if f.kind in ("place", "money", "date", "other")),
    ]
    if conditions:
        quoted = join_words([f'"{c}"' for c in conditions])
        warnings.append(
            f"Records aren't filtered during a crawl, so {'this condition is' if len(conditions) == 1 else 'these conditions are'} not applied: {quoted}. Filter the results afterwards."
        )
    for item in request.filters:
        if item.kind == "limit" and not settings_in(item.text).get("max_pages"):
            warnings.append(
                f'"{item.text}" isn\'t applied. Set the maximum number of pages to keep the crawl short.'
            )
        elif item.kind == "sort":
            warnings.append("Records are saved in the order they are found. Sort the results afterwards.")
        elif item.kind == "section":
            warnings.append(
                f'To stay inside "{item.text}", start from the address of that section or add an include pattern.'
            )
    left_out = [
        e for e in request.other_entities if not ((known := ENTITY_BY_NAME.get(e)) and known.data_type)
    ]
    if left_out and request.entity:
        names = join_words([plural(readable(e)) for e in left_out])
        warnings.append(
            f"One crawl collects one kind of record, so {names} were left out. Start another job for them."
        )
    known_hosts = [u.lower() for u in (*config.start_urls, *config.allowed_domains)]
    for host in dict.fromkeys(request.hosts):
        if not any(host.removeprefix("www.") in address for address in known_hosts):
            warnings.append(
                f"The instructions mention {host}, which isn't a start address. Add it if it should be crawled."
            )
    return warnings
