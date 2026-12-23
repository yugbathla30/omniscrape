"""Reads one JSON object out of a model's answer and checks it against a JSON Schema subset.

Supported keywords: type (also a list of types), properties, required, additionalProperties, items, enum, anyOf,
minItems, maxItems, minimum, maximum, maxLength, pattern, and $ref to #/$defs. That covers the schemas written here and
the ones pydantic generates.
"""

from __future__ import annotations

import json
import re
from typing import Any

_THINKING = re.compile(r"<(think|thinking|reasoning)>.*?</\1>", re.S | re.I)
_FENCE = re.compile(r"```[a-zA-Z0-9_-]*[ \t]*\r?\n?(.*?)```", re.S)
_MAX_CANDIDATES = 40


class InvalidAnswer(ValueError):
    """The text holds no usable JSON. The message says why, without repeating any content."""


def _no_constants(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


_decoder = json.JSONDecoder(parse_constant=_no_constants)


def parse_json(text: str, schema: dict[str, Any]) -> dict[str, Any]:
    """The first JSON object in `text` that fits `schema`. Fences, reasoning tags and prose around it are fine."""
    text = _THINKING.sub(" ", text).strip()
    if not text:
        raise InvalidAnswer("the answer was empty")
    problem = "the answer contains no complete JSON object"
    for candidate in _candidates(text):
        candidate = _wrap_bare_list(candidate, schema)
        if not isinstance(candidate, dict):
            continue
        value, errors = conform(candidate, schema)
        if not errors:
            return value
        if problem.startswith("the answer contains no"):
            problem = "; ".join(errors[:5])
    raise InvalidAnswer(problem)


def _candidates(text: str):
    """JSON values in order of trust: the whole text, fenced blocks, then anything that starts like JSON."""
    for source in (text, *(block.strip() for block in _FENCE.findall(text))):
        try:
            yield _decoder.decode(source)
        except ValueError:
            continue
    position, found = 0, 0
    while found < _MAX_CANDIDATES and (match := re.compile(r"[{\[]").search(text, position)):
        found += 1
        try:
            value, position = _decoder.raw_decode(text, match.start())
            yield value
        except (ValueError, RecursionError):
            position = match.start() + 1


def _wrap_bare_list(value: Any, schema: dict[str, Any]) -> Any:
    """Small models often send the list alone when the schema is an object holding one list."""
    properties = schema.get("properties", {})
    if isinstance(value, list) and len(properties) == 1:
        [(name, sub)] = properties.items()
        if sub.get("type") == "array":
            return {name: value}
    return value


def conform(
    value: Any, schema: dict[str, Any], root: dict[str, Any] | None = None, path: str = "answer"
) -> tuple[Any, list[str]]:
    """The value in the shape the schema asks for, plus what is wrong with it.

    Differences that lose nothing are fixed instead of reported: numbers where text is expected, a missing key that may be
    null, and unknown keys, which are dropped.
    """
    root = root if root is not None else schema
    if ref := schema.get("$ref"):
        schema = _resolve(ref, root)
    if options := schema.get("anyOf") or schema.get("oneOf"):
        problems: list[str] = []
        for option in options:
            fixed, errors = conform(value, option, root, path)
            if not errors:
                return fixed, []
            problems = problems or errors
        return value, problems
    if "enum" in schema:
        return _conform_enum(value, schema["enum"], path)

    types = schema.get("type")
    types = [types] if isinstance(types, str) else list(types or [])
    value = _coerce(value, types)
    if types and not any(_is_type(value, t) for t in types):
        return value, [f"{path} must be {' or '.join(types)}, not {_type_name(value)}"]
    if isinstance(value, dict):
        return _conform_object(value, schema, root, path)
    if isinstance(value, list):
        return _conform_list(value, schema, root, path)
    errors = []
    if isinstance(value, str):
        if (limit := schema.get("maxLength")) is not None and len(value) > limit:
            errors.append(f"{path} is longer than {limit} characters")
        if (pattern := schema.get("pattern")) and not re.search(pattern, value):
            errors.append(f"{path} does not match {pattern}")
    elif isinstance(value, int | float) and not isinstance(value, bool):
        if (low := schema.get("minimum")) is not None and value < low:
            errors.append(f"{path} is below {low}")
        if (high := schema.get("maximum")) is not None and value > high:
            errors.append(f"{path} is above {high}")
    return value, errors


def _conform_enum(value: Any, allowed: list[Any], path: str) -> tuple[Any, list[str]]:
    if value in allowed:
        return value, []
    if isinstance(value, str):
        folded = value.strip().lower().replace(" ", "_").replace("-", "_")
        for option in allowed:
            if isinstance(option, str) and option.lower() == folded:
                return option, []
    return value, [f"{path} must be one of {', '.join(map(str, allowed[:20]))}"]


def _conform_object(
    value: dict, schema: dict[str, Any], root: dict[str, Any], path: str
) -> tuple[dict, list[str]]:
    properties: dict[str, dict] = schema.get("properties", {})
    extra = schema.get("additionalProperties", True)
    result, errors = {}, []
    for key, item in value.items():
        if key in properties:
            result[key], problems = conform(item, properties[key], root, f"{path}.{key}")
            errors += problems
        elif isinstance(extra, dict):
            result[key], problems = conform(item, extra, root, f"{path}.{key}")
            errors += problems
        elif extra and not properties:
            result[key] = item
    for key in schema.get("required", []):
        if key not in result:
            if _allows_null(properties.get(key, {}), root):
                result[key] = None
            else:
                errors.append(f"{path}.{key} is missing")
    return result, errors


def _conform_list(
    value: list, schema: dict[str, Any], root: dict[str, Any], path: str
) -> tuple[list, list[str]]:
    errors = []
    if (low := schema.get("minItems")) is not None and len(value) < low:
        errors.append(f"{path} needs at least {low} entries")
    if (high := schema.get("maxItems")) is not None:
        value = value[:high]
    if not (items := schema.get("items")):
        return value, errors
    result = []
    for index, item in enumerate(value):
        fixed, problems = conform(item, items, root, f"{path}[{index}]")
        result.append(fixed)
        errors += problems
    return result, errors


def _coerce(value: Any, types: list[str]) -> Any:
    if not types or any(_is_type(value, t) for t in types):
        return value
    if "string" in types and isinstance(value, int | float) and not isinstance(value, bool):
        return str(value)
    if "boolean" in types and isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    if isinstance(value, str) and {"number", "integer"} & set(types):
        try:
            number = float(value)
        except ValueError:
            return value
        return int(number) if number.is_integer() and "integer" in types else number
    if "array" in types and isinstance(value, str | int | float):
        return [value]
    return value


def _is_type(value: Any, name: str) -> bool:
    match name:
        case "object":
            return isinstance(value, dict)
        case "array":
            return isinstance(value, list)
        case "string":
            return isinstance(value, str)
        case "boolean":
            return isinstance(value, bool)
        case "null":
            return value is None
        case "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        case "number":
            return isinstance(value, int | float) and not isinstance(value, bool)
    return False


def _type_name(value: Any) -> str:
    return next(
        (
            n
            for n in ("null", "boolean", "integer", "number", "string", "array", "object")
            if _is_type(value, n)
        ),
        "unknown",
    )


def _allows_null(schema: dict[str, Any], root: dict[str, Any]) -> bool:
    if ref := schema.get("$ref"):
        schema = _resolve(ref, root)
    types = schema.get("type")
    return (
        types == "null"
        or (isinstance(types, list) and "null" in types)
        or any(_allows_null(s, root) for s in schema.get("anyOf", []))
    )


def _resolve(ref: str, root: dict[str, Any]) -> dict[str, Any]:
    node: Any = root
    for part in ref.removeprefix("#/").split("/"):
        node = node.get(part, {}) if isinstance(node, dict) else {}
    return node


def is_strict(schema: dict[str, Any]) -> bool:
    """Whether every object lists all its keys as required and allows no others, which OpenAI's strict mode needs."""
    if schema.get("type") == "object" or "properties" in schema:
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is not False or set(schema.get("required", [])) != set(
            properties
        ):
            return False
        if not all(is_strict(sub) for sub in properties.values()):
            return False
    children = [schema["items"]] if isinstance(schema.get("items"), dict) else []
    children += schema.get("anyOf", []) + list(schema.get("$defs", {}).values())
    return all(is_strict(child) for child in children)
