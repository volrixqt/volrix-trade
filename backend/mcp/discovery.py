from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .schema import problems

SEARCH = "search_tools"
GET = "get_tools"
NAMES = frozenset({SEARCH, GET})
PAGE_BYTES = 400_000
MAX_TEXT = 60_000
DEFAULT_LIMIT = 8
MAX_LIMIT = 25
MAX_NAMES = 50
MAX_ALSO = 40
MAX_SUMMARY = 160
KINDS = ("read", "change", "destructive")
STALE = "The tool list changed since this cursor was made: list again without a cursor."
BAD_CURSOR = "Invalid cursor."

STOPWORDS = frozenset(
    "a an and are as at be by can do for from get give how i in is it me my of on or our show some tell that the "
    "their them this to use want what when which with you your all any now right current tool tools available "
    "new please".split()
)


def stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    for suffix in ("ing", "ion", "ed"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            word = word[: -len(suffix)]
            if (len(word) > 4 and word[-1] == word[-2] and word[-1] in "bdgmnprt") or (
                len(word) > 5 and word.endswith("ll")
            ):
                word = word[:-1]
            break
    return word[:-1] if len(word) > 4 and word.endswith("e") else word


ALIASES = {
    "check": "validate verify verified verification",
    "update": "edit change",
    "guide": "help docs documentation tutorial howto write example sdk instruction learn explain",
}
SAME = {stem(word): stem(target) for target, forms in ALIASES.items() for word in forms.split()}


def words(text: str) -> list[str]:
    stems = (stem(word) for word in re.findall(r"[a-z0-9&]+", text.lower()) if word not in STOPWORDS)
    return [SAME.get(item, item) for item in stems]


ACTIONS = frozenset(
    words(
        "place buy sell cancel modify convert exit create delete set add remove update edit change square close "
        "deploy run start stop subscribe pause resume kill login logout enable disable revoke link unlink import "
        "mark reenter retry enter sync refresh restart reset rebuild build send"
    )
)


def kind(tool: dict[str, Any]) -> str:
    notes = tool.get("annotations") or {}
    if notes.get("destructiveHint") is True:
        return "destructive"
    return "read" if notes.get("readOnlyHint") is True else "change"


def summary(tool: dict[str, Any]) -> str:
    text = " ".join(str(tool.get("description") or "").split())
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return first if len(first) <= MAX_SUMMARY else first[: MAX_SUMMARY - 1] + "…"


def version_of(tools: list[dict[str, Any]], app_version: str) -> str:
    text = json.dumps({"app": app_version, "tools": tools}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


_LOCK = threading.Lock()


@dataclass(frozen=True)
class Indexed:
    tool: dict[str, Any]
    name: frozenset[str]
    title: frozenset[str]
    description: frozenset[str]
    kind: str
    entry: dict[str, Any]


@dataclass
class Catalog:
    tools: list[dict[str, Any]]
    version: str
    by_name: dict[str, dict[str, Any]] = field(default_factory=dict)
    index: list[Indexed] = field(default_factory=list)
    sizes: tuple[int, ...] = ()
    entries_by_name: dict[str, dict[str, Any]] = field(default_factory=dict)
    all_read_only: bool = False
    meta_dict: dict[str, Any] = field(default_factory=dict)
    default_pages: dict[int, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def of(cls, tools: list[dict[str, Any]], app_version: str) -> Catalog:
        found = cls(tools, version_of(tools, app_version))
        found.by_name = {tool["name"]: tool for tool in tools}
        found.sizes = tuple(len(json.dumps(tool, ensure_ascii=False)) for tool in tools)
        indexed: list[Indexed] = []
        entries_by_name: dict[str, dict[str, Any]] = {}
        all_read = True
        for tool in tools:
            tool_kind = kind(tool)
            if tool_kind != "read":
                all_read = False
            entry = _entry(tool, tool_kind)
            entries_by_name[tool["name"]] = entry
            indexed.append(
                Indexed(
                    tool,
                    frozenset(words(tool["name"].replace("_", " "))),
                    frozenset(words(str(tool.get("title") or ""))),
                    frozenset(words(str(tool.get("description") or ""))),
                    tool_kind,
                    entry,
                )
            )
        found.index = indexed
        found.entries_by_name = entries_by_name
        found.all_read_only = all_read
        found.meta_dict = {"catalog_version": found.version, "tool_count": len(tools)}
        found.default_pages = {PAGE_BYTES: _build_page(found, 0, PAGE_BYTES)}
        return found


def app_version(app: Any) -> str:
    return str(getattr(app, "version", "") or "")


def cached(app: Any, key: str, build: Callable[[], list[dict[str, Any]]]) -> Catalog:
    store = getattr(app.state, "mcp_catalogs", None)
    if store is not None:
        found = store.get(key)
        if found is not None:
            return found
    with _LOCK:
        store = getattr(app.state, "mcp_catalogs", None)
        if store is None:
            store = app.state.mcp_catalogs = {}
        found = store.get(key)
        if found is None:
            found = store[key] = Catalog.of(build(), app_version(app))
        return found


def meta(catalog: Catalog) -> dict[str, Any]:
    return dict(catalog.meta_dict) if catalog.meta_dict else {"catalog_version": catalog.version, "tool_count": len(catalog.tools)}


def _cursor(version: str, offset: int) -> str:
    return base64.urlsafe_b64encode(json.dumps([version, offset]).encode()).decode().rstrip("=")


def _offset(cursor: Any, version: str) -> int | str:
    if not isinstance(cursor, str) or not cursor or len(cursor) > 200:
        return BAD_CURSOR
    try:
        found = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, binascii.Error):
        return BAD_CURSOR
    if not (isinstance(found, list) and len(found) == 2 and isinstance(found[1], int) and found[1] >= 0):
        return BAD_CURSOR
    return found[1] if found[0] == version else STALE


def _build_page(catalog: Catalog, start: int, budget: int) -> dict[str, Any]:
    shown: list[dict[str, Any]] = []
    size = 0
    sizes = catalog.sizes
    for index in range(start, len(catalog.tools)):
        size += sizes[index]
        if shown and size > budget:
            break
        shown.append(catalog.tools[index])
    result: dict[str, Any] = {"tools": shown, "_meta": meta(catalog)}
    end = start + len(shown)
    if end < len(catalog.tools):
        result["nextCursor"] = _cursor(catalog.version, end)
    return result


def page(catalog: Catalog, cursor: Any = None, budget: int | None = None) -> dict[str, Any] | str:
    effective = PAGE_BYTES if budget is None else budget
    if cursor is None:
        cached_page = catalog.default_pages.get(effective)
        if cached_page is not None:
            return cached_page
    start = 0
    if cursor is not None:
        start = _offset(cursor, catalog.version)
        if isinstance(start, str):
            return start
    return _build_page(catalog, start, effective)


SEARCH_SCHEMA = {
    "name": SEARCH,
    "title": "Search tools",
    "description": (
        "Find this instance's tools for a task. Ranked by the tool's name first (how many of its words the query "
        "names, then how much of it), then its title, then its description; word forms count as one (strategies "
        "and strategy, creating and create, stopped and stop) and validate or verify as check. A query that asks "
        "for no change (no create, start, stop, exit, set…) lists the tools that only read first. Each match has "
        "name, title, a one-line summary, kind (read: changes nothing; change: changes settings or records; "
        "destructive: places, changes or cancels orders, stops trading or deletes) and inputSchema. total counts "
        "every match; pass offset=next_offset for more, or get_tools for full definitions. Every tool this "
        "instance lists can be called by name, found here or not."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 500, "description": "What the tool should do."},
            "kind": {
                "type": "string",
                "enum": ["read", "change", "destructive", "write"],
                "description": "Only tools of this kind; write is change or destructive.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_LIMIT,
                "description": f"Matches to return. Default {DEFAULT_LIMIT}.",
            },
            "offset": {"type": "integer", "minimum": 0, "description": "Skip this many matches: next_offset."},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
    "annotations": {"title": "Search tools", "readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
}
GET_SCHEMA = {
    "name": GET,
    "title": "Tool definitions",
    "description": (
        f"The full definitions of tools by exact name (at most {MAX_NAMES}), as tools/list gives them: name, "
        "title, description, inputSchema and annotations. unknown lists the names this instance doesn't offer."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "names": {
                "type": "array",
                "items": {"type": "string", "maxLength": 100},
                "minItems": 1,
                "maxItems": MAX_NAMES,
                "description": "Tool names, e.g. create_strategy.",
            }
        },
        "required": ["names"],
        "additionalProperties": False,
    },
    "annotations": {"title": "Tool definitions", "readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
}
SCHEMAS = (SEARCH_SCHEMA, GET_SCHEMA)


def rank(
    catalog: Catalog, query: str, wanted: str | None = None, *, asked: set[str] | None = None
) -> list[dict[str, Any]]:
    tokens = asked if asked is not None else set(words(query))
    if not tokens:
        return []
    reads_first = not tokens & ACTIONS
    ranks = []
    for position, entry in enumerate(catalog.index):
        sort = entry.kind
        if (wanted == "write" and sort == "read") or (wanted not in (None, "write") and sort != wanted):
            continue
        hits = len(entry.name & tokens)
        title = len(entry.title & tokens)
        described = len(entry.description & tokens)
        if not (hits or title or described):
            continue
        direct = len((entry.name | entry.title) & tokens)
        cover = hits / len(entry.name) if entry.name else 0.0
        tier = 1 if reads_first and sort != "read" else 0
        ranks.append((tier, -direct, -hits, -cover, -title, -described, position))
    ranks.sort()
    return [catalog.index[item[-1]].tool for item in ranks]


def _entry(tool: dict[str, Any], tool_kind: str | None = None) -> dict[str, Any]:
    return {
        "name": tool["name"],
        "title": tool.get("title") or tool["name"],
        "summary": summary(tool),
        "kind": kind(tool) if tool_kind is None else tool_kind,
        "inputSchema": tool.get("inputSchema") or {"type": "object"},
    }


def _fits(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _search_with_text(catalog: Catalog, arguments: dict[str, Any]) -> tuple[dict[str, Any], str]:
    query_text = str(arguments["query"])
    asked = set(words(query_text))
    found = rank(catalog, query_text, arguments.get("kind"), asked=asked)
    offset = int(arguments.get("offset") or 0)
    limit = int(arguments.get("limit") or DEFAULT_LIMIT)
    chosen = found[offset : offset + limit]
    read_note = bool(asked & ACTIONS and catalog.all_read_only)
    entries = catalog.entries_by_name
    while True:
        end = offset + len(chosen)
        payload: dict[str, Any] = {
            "query": arguments["query"],
            "total": len(found),
            "offset": offset,
            "tools": [entries[tool["name"]] for tool in chosen],
        }
        if end < len(found):
            payload["next_offset"] = end
            payload["also_matching"] = [tool["name"] for tool in found[end : end + MAX_ALSO]]
            payload["hint"] = (
                f"{len(found) - end} more tool(s) match: call search_tools again with offset={end}, or get_tools "
                "with names from also_matching."
            )
        elif not found:
            payload["hint"] = "No tool matches. Try other words, or tools/list for every tool."
        if read_note:
            payload["note"] = "Every tool listed here only reads: nothing can be changed through this connection."
        payload["catalog_version"] = catalog.version
        text = _fits(payload)
        if len(text) <= MAX_TEXT or len(chosen) <= 1:
            return payload, text
        chosen = chosen[:-1]


def search(catalog: Catalog, arguments: dict[str, Any]) -> dict[str, Any]:
    payload, _ = _search_with_text(catalog, arguments)
    return payload


def _get_with_text(catalog: Catalog, arguments: dict[str, Any]) -> tuple[dict[str, Any], str]:
    names = list(dict.fromkeys(str(name) for name in arguments["names"]))
    known = [catalog.by_name[name] for name in names if name in catalog.by_name]
    payload: dict[str, Any] = {
        "tools": known,
        "unknown": [name for name in names if name not in catalog.by_name],
        "catalog_version": catalog.version,
    }
    text = _fits(payload)
    while len(text) > MAX_TEXT and len(payload["tools"]) > 1:
        left = payload["tools"].pop()
        payload.setdefault("left_out", []).insert(0, left["name"])
        if "hint" not in payload:
            payload["hint"] = "Too long for one reply: call get_tools again with the names in left_out."
        text = _fits(payload)
    return payload, text


def get(catalog: Catalog, arguments: dict[str, Any]) -> dict[str, Any]:
    payload, _ = _get_with_text(catalog, arguments)
    return payload


def call(catalog: Catalog, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    schema = SEARCH_SCHEMA if name == SEARCH else GET_SCHEMA
    wrong = problems(schema["inputSchema"], arguments)
    if wrong:
        return {"content": [{"type": "text", "text": " ".join(wrong)}], "isError": True}
    _, text = _search_with_text(catalog, arguments) if name == SEARCH else _get_with_text(catalog, arguments)
    return {"content": [{"type": "text", "text": text}], "isError": False}
