from __future__ import annotations

import logging
import re
from datetime import date
from functools import lru_cache
from typing import Any

log = logging.getLogger("volrix.mcp")

TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
MAX_PROBLEMS = 5


@lru_cache(maxsize=1024)
def compiled(pattern: str) -> re.Pattern[str] | None:
    try:
        return re.compile(pattern)
    except re.error:
        return None


def drop_bad_patterns(node: Any, owner: str = "") -> None:
    if isinstance(node, list):
        for item in node:
            drop_bad_patterns(item, owner)
        return
    if not isinstance(node, dict):
        return
    pattern = node.get("pattern")
    if isinstance(pattern, str) and compiled(pattern) is None:
        log.warning("MCP tool %s: dropped a pattern that doesn't compile: %r", owner, pattern)
        del node["pattern"]
    for value in node.values():
        drop_bad_patterns(value, owner)


def _name(where: str) -> str:
    return where or "arguments"


def _date(value: str) -> bool:
    if not DATE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def problems(schema: Any, value: Any, where: str = "") -> list[str]:
    if not isinstance(schema, dict):
        return []
    for key in ("anyOf", "oneOf"):
        options = schema.get(key)
        if isinstance(options, list) and options:
            if not any(not problems(option, value, where) for option in options):
                return [f"{_name(where)} doesn't match any allowed form."]
    for option in schema.get("allOf") or []:
        found = problems(option, value, where)
        if found:
            return found
    kind = schema.get("type")
    if kind is not None:
        kinds = kind if isinstance(kind, list) else [kind]
        if not any(TYPES.get(k, lambda v: True)(value) for k in kinds):
            return [f"{_name(where)} must be {' or '.join(map(str, kinds))}."]
    if "const" in schema and value != schema["const"]:
        return [f"{_name(where)} must be {schema['const']!r}."]
    if isinstance(schema.get("enum"), list) and value not in schema["enum"]:
        return [f"{_name(where)} must be one of {', '.join(map(repr, schema['enum']))}."]
    found: list[str] = []
    if TYPES["number"](value):
        if "minimum" in schema and value < schema["minimum"]:
            found.append(f"{_name(where)} must be at least {schema['minimum']}.")
        if "maximum" in schema and value > schema["maximum"]:
            found.append(f"{_name(where)} must be at most {schema['maximum']}.")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            found.append(f"{_name(where)} must be more than {schema['exclusiveMinimum']}.")
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            found.append(f"{_name(where)} must be less than {schema['exclusiveMaximum']}.")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            found.append(f"{_name(where)} is too short.")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            found.append(f"{_name(where)} is too long.")
        pattern = compiled(schema["pattern"]) if isinstance(schema.get("pattern"), str) else None
        if pattern is not None and not pattern.search(value):
            found.append(f"{_name(where)} isn't in the expected form.")
        if schema.get("format") == "date" and not _date(value):
            found.append(f"{_name(where)} must be a date like 2026-11-29.")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            found.append(f"{_name(where)} needs at least {schema['minItems']} item(s).")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            found.append(f"{_name(where)} takes at most {schema['maxItems']} item(s).")
        items = schema.get("items")
        if isinstance(items, dict):
            for index, item in enumerate(value):
                found.extend(problems(items, item, f"{_name(where)}[{index}]"))
                if len(found) >= MAX_PROBLEMS:
                    break
    if isinstance(value, dict):
        properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        missing = [key for key in schema.get("required") or [] if value.get(key) is None]
        if missing:
            found.append(f"Missing: {', '.join(missing)}.")
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            inner = f"{where}.{key}" if where else str(key)
            if key in properties:
                if item is None:
                    continue
                found.extend(problems(properties[key], item, inner))
            elif extra is False:
                found.append(f"Unknown argument {inner}.")
            elif isinstance(extra, dict):
                found.extend(problems(extra, item, inner))
            if len(found) >= MAX_PROBLEMS:
                break
    return found[:MAX_PROBLEMS]
