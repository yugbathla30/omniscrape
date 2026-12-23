"""The part of planning that is the same with and without a model: bots, steps, summary, and the person's own choices.

Bots are always chosen here, from the kinds of data and what the site is like, and never by a model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from omniscrape.contracts import (
    ALL_DATA_TYPES,
    DataType,
    ExtractionPlan,
    FieldSpec,
    JobConfig,
    PageDocument,
    SchemaSpec,
    SiteProfile,
    SiteTrait,
)
from omniscrape.enums import BotType, ExportFormat, RenderMode
from omniscrape.planner.vocabulary import SCHEMA_ORG, join_words, plural, readable

MAX_HINTS = 30
_SURE = 0.5  # confidence a site trait needs before it changes the plan
_NAMED_FIELDS = 10

DATA_LABELS: dict[DataType, str] = {
    "custom": "your own fields",
    "articles": "articles",
    "tables": "tables",
    "structured": "structured data",
    "comments": "comments",
    "media": "media",
    "documents": "documents",
    "api": "API data",
}
_ALONE: dict[DataType, str] = {
    "comments": "comments and reviews",
    "media": "images, videos and audio",
}  # when it's the only kind
BOT_LABELS: dict[BotType, str] = {
    BotType.DISCOVERY: "Discovery",
    BotType.BROWSER: "Browser",
    BotType.API: "API",
    BotType.DOCUMENT: "Document",
    BotType.STRUCTURED_DATA: "Structured data",
    BotType.MEDIA: "Media",
    BotType.VALIDATION: "Validation",
}
FORMAT_LABELS: dict[ExportFormat, str] = {
    ExportFormat.CSV: "CSV",
    ExportFormat.JSON: "JSON",
    ExportFormat.JSONL: "JSON Lines",
    ExportFormat.XLSX: "an Excel file",
    ExportFormat.SQLITE: "an SQLite database",
    ExportFormat.POSTGRES: "an SQL file for PostgreSQL",
    ExportFormat.POSTGRES_TABLE: "a table in your PostgreSQL database",
}
BOT_FOR_DATA: dict[DataType, BotType] = {
    "documents": BotType.DOCUMENT,
    "media": BotType.MEDIA,
    "api": BotType.API,
    "structured": BotType.STRUCTURED_DATA,
}


@dataclass
class Draft:
    """What to collect, before the person's own settings and the site's traits are applied."""

    schema: SchemaSpec | None = None
    data_types: list[DataType] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    optional: set[str] = field(default_factory=set)  # fields asked for only "if available"
    general: bool = False  # nothing specific was asked for
    needs_browser: bool = False


def has_trait(profile: SiteProfile | None, *names: SiteTrait) -> bool:
    if profile is None:
        return False
    found = (profile.traits.get(name) for name in names)
    return any(signal and signal.detected and signal.confidence >= _SURE for signal in found)


def assemble(draft: Draft, config: JobConfig, profile: SiteProfile | None, *, planner: str) -> ExtractionPlan:
    warnings = list(draft.warnings)
    schema, data_types = _apply_choices(draft, config, warnings)
    bots = list(dict.fromkeys(config.bot_types)) or choose_bots(
        data_types, schema, config, profile, needs_browser=draft.needs_browser
    )
    warnings += _check(bots, data_types, config, profile)
    return ExtractionPlan(
        summary=_summary(schema, data_types),
        planner=planner,
        extraction_schema=schema,
        bot_types=bots,
        data_types=data_types,
        url_hints=clean_hints(draft.hints),
        steps=_steps(schema, data_types, bots, config, profile, draft.optional),
        warnings=list(dict.fromkeys(warnings)),
    )


def _apply_choices(
    draft: Draft, config: JobConfig, warnings: list[str]
) -> tuple[SchemaSpec | None, list[DataType]]:
    """The person's schema and data types where given, the draft's everywhere else."""
    schema = config.extraction_schema or draft.schema
    types: list[DataType] = list(config.data_types)
    if not types:
        types = [] if config.extraction_schema and draft.general else list(draft.data_types)
        if schema:
            types.append("custom")
        for data_type in ("documents", "media"):  # picking one of these bots says what is wanted
            if BOT_FOR_DATA[data_type] in config.bot_types:
                types.append(data_type)
    types = [t for t in ALL_DATA_TYPES if t in types]
    if "custom" in types and schema is None:
        warnings.append("Custom data needs fields. Describe them in the instructions or add them by hand.")
    if schema and "custom" not in types:
        warnings.append(
            "The fields won't be filled, because custom data isn't selected. Select it to use them."
        )
        schema = config.extraction_schema
    return schema, types


def choose_bots(
    data_types: list[DataType],
    schema: SchemaSpec | None,
    config: JobConfig,
    profile: SiteProfile | None,
    *,
    needs_browser: bool = False,
) -> list[BotType]:
    """Discovery and Validation always, the rest when the request or the site calls for them."""
    wanted = {BotType.DISCOVERY, BotType.VALIDATION}
    wanted |= {BOT_FOR_DATA[t] for t in data_types if t in BOT_FOR_DATA}
    if config.render is not RenderMode.NEVER and (
        needs_browser or config.render is RenderMode.ALWAYS or _wants_browser(profile)
    ):
        wanted.add(BotType.BROWSER)
    if has_trait(profile, "api_backed") or (profile and profile.api_endpoints):
        wanted.add(BotType.API)
    # Detail pages often carry JSON-LD even when the start page has none, and reading stored pages costs little.
    if has_trait(profile, "structured_data") or (schema and schema.entity in SCHEMA_ORG):
        wanted.add(BotType.STRUCTURED_DATA)
    return [bot for bot in BotType if bot in wanted]


def _needs_javascript(profile: SiteProfile | None) -> bool:
    return bool(profile and profile.render_required) or has_trait(
        profile, "javascript_heavy", "single_page_app"
    )


def _wants_browser(profile: SiteProfile | None) -> bool:
    return _needs_javascript(profile) or has_trait(profile, "infinite_scroll")


def _check(
    bots: list[BotType], data_types: list[DataType], config: JobConfig, profile: SiteProfile | None
) -> list[str]:
    """Combinations that can't give the expected result."""
    warnings = []
    if config.render is RenderMode.NEVER and _needs_javascript(profile):
        warnings.append(
            "This site builds its pages with JavaScript, but rendering is turned off, so content will be missing. Set rendering to automatic."
        )
    elif BotType.BROWSER not in bots and _needs_javascript(profile):
        warnings.append(
            "This site builds its pages with JavaScript, but the Browser bot isn't selected, so content will be missing. Add the Browser bot."
        )
    elif BotType.BROWSER not in bots and has_trait(profile, "infinite_scroll"):
        warnings.append(
            "This site loads more entries as you scroll. Without the Browser bot, only the first ones are collected."
        )
    if config.bot_types:
        if BotType.DISCOVERY not in bots and config.follow_links:
            warnings.append("The Discovery bot isn't selected, so links to other pages aren't followed.")
        if BotType.VALIDATION not in bots:
            warnings.append(
                "The Validation bot isn't selected, so records aren't checked, cleaned up or compared for duplicates."
            )
        for data_type, bot in BOT_FOR_DATA.items():
            if data_type in data_types and bot not in bots:
                label = DATA_LABELS[data_type]
                warnings.append(
                    f"{label[0].upper()}{label[1:]} can't be collected without the {BOT_LABELS[bot]} bot. Add it, or leave {label} out."
                )
    if (
        has_trait(profile, "documents")
        and "documents" not in data_types
        and BotType.DOCUMENT not in bots
        and not config.data_types
    ):
        warnings.append(
            "This site also links to documents such as PDFs. Mention documents in the instructions to read them too."
        )
    if profile and profile.failure:
        warnings.append("The site couldn't be inspected, so this plan is based on the instructions alone.")
    return warnings


# --------------------------------------------------------------------------- words for people


def entity_label(schema: SchemaSpec) -> str:
    return readable(schema.entity)


def _field_list(fields: list[FieldSpec], optional: set[str] = frozenset()) -> str:
    names = [readable(f.name) + (" (if available)" if f.name in optional else "") for f in fields]
    if len(names) > _NAMED_FIELDS:
        names = [*names[: _NAMED_FIELDS - 1], f"{len(names) - _NAMED_FIELDS + 1} more fields"]
    return join_words(names)


def _summary(schema: SchemaSpec | None, data_types: list[DataType]) -> str:
    own = (
        {"article": "articles", "review": "comments", "comment": "comments"}.get(schema.entity)
        if schema
        else None
    )
    kinds = [t for t in data_types if t not in ("custom", own)]
    others = (
        [_ALONE.get(kinds[0], DATA_LABELS[kinds[0]])] if len(kinds) == 1 else [DATA_LABELS[t] for t in kinds]
    )
    if schema and "custom" in data_types:
        text = f"Collect {plural(entity_label(schema))} with {_field_list(schema.fields)}"
        return f"{text}. Also collect {join_words(others)}." if others else f"{text}."
    return f"Collect {join_words(others)}." if others else "Crawl the site and save its pages."


def _steps(
    schema: SchemaSpec | None,
    data_types: list[DataType],
    bots: list[BotType],
    config: JobConfig,
    profile: SiteProfile | None,
    optional: set[str],
) -> list[str]:
    steps = []
    custom = schema is not None and "custom" in data_types
    host = urlsplit(config.start_urls[0]).netloc.removeprefix("www.")
    if len(config.start_urls) > 1:
        host = f"{len(config.start_urls)} addresses"
    if BotType.DISCOVERY in bots and config.follow_links and config.max_depth > 0:
        target = (
            f", starting with the ones that look like {plural(entity_label(schema))}"
            if custom and schema and schema.entity != "item"
            else ""
        )
        steps.append(f"Start at {host} and follow links{target}.")
        if config.use_sitemap and profile and profile.sitemap_urls:
            steps.append("Use the site's sitemap to find more pages.")
    else:
        steps.append(
            f"Read the start page{'s' if len(config.start_urls) > 1 else f' on {host}'} without following links."
        )
    if BotType.BROWSER in bots:
        scroll = (
            " and scroll down to load more entries"
            if has_trait(profile, "infinite_scroll") and config.max_scrolls
            else ""
        )
        steps.append(f"Open pages that need JavaScript in a browser{scroll}.")
    if BotType.API in bots:
        steps.append("Read data from the site's own API where it's publicly available.")
    if custom and schema:
        steps.append(f"Extract {_field_list(schema.fields, optional)} from each {entity_label(schema)}.")
    if "articles" in data_types:
        steps.append("Save each article with its title, author, date and text.")
    if "tables" in data_types:
        steps.append("Save every table row under its column names.")
    if "comments" in data_types:
        steps.append("Save comments and reviews as separate records.")
    if BotType.STRUCTURED_DATA in bots:
        steps.append("Read structured data embedded in the pages, such as JSON-LD.")
    if "documents" in data_types and BotType.DOCUMENT in bots:
        steps.append("Download linked documents and read their text, tables and details.")
    if "media" in data_types and BotType.MEDIA in bots:
        steps.append("List images, videos and audio with their alt text, captions and sizes.")
    if BotType.VALIDATION in bots:
        steps.append("Clean up the values, check required fields and mark duplicates.")
    limit = f"Stop after {config.max_pages:,} pages at the latest"
    label = FORMAT_LABELS[config.output_format]
    steps.append(f"{limit}, then export the results as {label}." if config.export_on_finish else f"{limit}.")
    return steps


def clean_hints(hints: list[str]) -> list[str]:
    """Lower-case words that can appear in an address, without repeats."""
    cleaned = (re.sub(r"[^\w-]+", "-", hint.strip().lower()).strip("-_") for hint in hints)
    return list(dict.fromkeys(h for h in cleaned if 2 <= len(h) <= 40))[:MAX_HINTS]


# --------------------------------------------------------------------------- the start page as a hint

_SCHEMA_ORG_TYPES = {
    "JobPosting": "job_opening", "Product": "product", "Event": "event", "Recipe": "recipe", "Book": "book", "Movie": "movie", "Course": "course",
    "Restaurant": "restaurant", "Hotel": "hotel", "SoftwareApplication": "app", "RealEstateListing": "property", "Vehicle": "vehicle", "Car": "vehicle",
}  # fmt: skip
_TYPE_IN_PAGE = re.compile(
    r"""(?:"@type"\s*:\s*\[?\s*"|itemtype\s*=\s*["']https?://schema\.org/)([A-Za-z]+)"""
)


def entity_on_page(sample: PageDocument | None) -> str | None:
    """The record type the start page itself declares through schema.org, if any."""
    if sample is None:
        return None
    types = _TYPE_IN_PAGE.findall(sample.html[:2_000_000])
    return next((entity for name in types if (entity := _SCHEMA_ORG_TYPES.get(name))), None)
