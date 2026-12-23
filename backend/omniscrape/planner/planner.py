"""Turns instructions into an extraction plan, with a model when there is one and with rules otherwise."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from omniscrape.contracts import (
    ALL_DATA_TYPES,
    ExtractionPlan,
    FieldSpec,
    JobConfig,
    PageDocument,
    SchemaSpec,
    SiteProfile,
)
from omniscrape.enums import FieldType
from omniscrape.errors import LLMError
from omniscrape.llm.base import LLMProvider
from omniscrape.llm.page import UNTRUSTED_NOTE, data_block, skeleton
from omniscrape.logging import get_logger
from omniscrape.planner.assemble import Draft, assemble
from omniscrape.planner.parser import parse_instruction
from omniscrape.planner.rules import (
    MAX_FIELDS,
    entity_hints,
    plan_with_rules,
    request_warnings,
)
from omniscrape.planner.vocabulary import infer_type, slug

log = get_logger(__name__)

_OUTLINE_CHARS = 10_000
_MAX_INSTRUCTION = 4000
_MAX_DESCRIPTION = 200
# Record types other extractors use. A custom record gets its own name so the two don't mix.
_TAKEN = {"image": "photo", "video": "video_entry", "audio": "audio_entry", "document": "document_entry", "table_row": "row", "structured": "item", "api_item": "item", "feed_item": "item"}  # fmt: skip

_SYSTEM = f"""You plan data collection for a web crawler. From a person's instructions you decide what one record looks like.

- entity: what one record is, as a singular snake_case name, for example job_opening.
- fields: the fields the person asked for, in their order and named in snake_case with their words. Don't add fields they didn't
  ask for, except one that names the record when it is missing. If they named no fields, choose the 4 to 8 most useful ones.
- type: the closest type. Use currency for money, url for links, image for pictures and list when a record has several values.
- description: a few words that help to find the value on a page. Leave it empty when the name says it all.
- required: true only for the name or title of the record and for fields the person says must be there.
- identity: true for the fields that together tell two records apart, usually the name and one or two others.
- data_types: what to collect. "custom" for records with fields. Add others only when the instructions ask for them:
  "articles" (news and blog text), "tables", "structured" (JSON-LD and similar), "comments" (comments and reviews),
  "media" (images, video, audio), "documents" (PDF and office files), "api" (JSON or XML endpoints).
- url_hints: up to 15 single words in the site's language that addresses or link texts of relevant pages are likely to contain.

When the instructions ask only for articles, tables, media or documents without particular fields, return no fields.
When there are no instructions, describe the main kind of record that the page shows.

{UNTRUSTED_NOTE}"""

_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "entity": {"type": "string"},
        "fields": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "type": {"type": "string", "enum": [t.value for t in FieldType]},
                    "description": {"type": "string"},
                    "required": {"type": "boolean"},
                    "identity": {"type": "boolean"},
                },
                "required": ["name", "type", "description", "required", "identity"],
                "additionalProperties": False,
            },
        },
        "data_types": {"type": "array", "items": {"type": "string", "enum": list(ALL_DATA_TYPES)}},
        "url_hints": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["entity", "fields", "data_types", "url_hints"],
    "additionalProperties": False,
}


async def make_plan(
    instruction: str,
    config: JobConfig,
    profile: SiteProfile | None,
    sample: PageDocument | None,
    llm: LLMProvider | None,
) -> ExtractionPlan:
    """The plan for a job. A model failure is never raised: the rules take over and a warning says why."""
    instruction = instruction.strip()[:_MAX_INSTRUCTION]
    # A schema of the person's own leaves nothing for a model to decide.
    if llm is None or config.extraction_schema is not None or not (instruction or sample):
        return await asyncio.to_thread(plan_with_rules, instruction, config, profile, sample)
    try:
        prompt = await asyncio.to_thread(_prompt, instruction, config, profile, sample)
        answer = await llm.complete_json(system=_SYSTEM, prompt=prompt, schema=_PLAN_SCHEMA)
        draft = _draft(answer, instruction, config)
    except LLMError as exc:
        reason = exc.message
    except Exception as exc:  # a broken provider or an unforeseen answer must not fail the job
        log.exception("model_plan_failed", provider=llm.name, model=llm.model)
        reason = f"The model's answer couldn't be used ({type(exc).__name__})."
    else:
        return assemble(draft, config, profile, planner=f"{llm.name}:{llm.model}")
    log.warning("model_plan_failed", provider=llm.name, model=llm.model, reason=reason)
    plan = await asyncio.to_thread(plan_with_rules, instruction, config, profile, sample)
    plan.warnings.insert(0, f"The model couldn't be used, so the plan comes from built-in rules. {reason}")
    return plan


def _prompt(
    instruction: str, config: JobConfig, profile: SiteProfile | None, sample: PageDocument | None
) -> str:
    parts = [f"Instructions:\n{instruction}" if instruction else "There are no instructions."]
    site = [f"Start address: {config.start_urls[0]}"]
    if profile:
        traits = [name for name, signal in profile.traits.items() if signal.detected]
        site += [f"Site traits: {', '.join(traits)}"] if traits else []
        site += [f"Page title: {profile.title[:200]}"] if profile.title else []
        site += [f"Page description: {profile.description[:300]}"] if profile.description else []
    if sample is not None:
        site.append(f"Outline of the start page:\n{skeleton(sample, _OUTLINE_CHARS)}")
    parts.append(f"About the site:\n{data_block('\n'.join(site))}")
    return "\n\n".join(parts)


def _draft(answer: dict[str, Any], instruction: str, config: JobConfig) -> Draft:
    """The model's answer as a draft. Only names, types and hints are taken from it, and everything is cleaned first."""
    request = parse_instruction(instruction)
    draft = Draft(
        needs_browser=request.needs_browser,
        warnings=request_warnings(request, config),
        optional={f.name for f in request.fields if f.optional},
    )
    entity = slug(answer["entity"])[:60].strip("_") or "item"
    entity = _TAKEN.get(entity, entity)
    fields = _clean_fields(answer["fields"])
    if fields:
        draft.schema = SchemaSpec(entity=entity, fields=fields)
    draft.data_types = [t for t in ALL_DATA_TYPES if t in answer["data_types"] and t != "custom"]
    if draft.schema:
        draft.data_types.insert(0, "custom")
    if not draft.data_types:
        raise LLMError("The model named nothing to collect.")
    draft.general = not instruction
    hints = [h for h in answer["url_hints"] if isinstance(h, str) and len(h.split()) <= 3]
    draft.hints = [*request.hints, *hints[:15], *(entity_hints(entity) if draft.schema else [])]
    return draft


def _clean_fields(raw: list[dict[str, Any]]) -> list[FieldSpec]:
    fields: dict[str, FieldSpec] = {}
    for item in raw:
        name = slug(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", item["name"]))[:60].strip("_")
        if not re.match(r"^[a-z]", name) or name in fields:
            continue
        kind = FieldType(item["type"])
        if kind is FieldType.TEXT:  # small models label nearly everything as text
            kind = infer_type(name)
        description = " ".join(item["description"].split())[:_MAX_DESCRIPTION]
        if (
            "://" in description or "www." in description
        ):  # shown to people, so nothing a page could advertise
            description = ""
        fields[name] = FieldSpec(
            name=name,
            type=kind,
            description=description,
            required=item["required"],
            identity=item["identity"],
        )
        if len(fields) == MAX_FIELDS:
            break
    chosen = list(fields.values())
    if chosen and not any(f.identity for f in chosen):
        main = next((f for f in chosen if f.required), None) or next(
            (f for f in chosen if f.name.split("_")[-1] in ("name", "title")), chosen[0]
        )
        main.identity = main.required = True
    if len(chosen) > 1 and all(f.required for f in chosen):
        # Requiring everything would reject most real records.
        for spec in chosen:
            spec.required = spec.identity
    return chosen
