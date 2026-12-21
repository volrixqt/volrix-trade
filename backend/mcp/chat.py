from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from . import discovery
from .server import (
    Caller,
    Prepared,
    _error,
    _result,
    execute_prepared,
    handle,
    listed,
    looks_only,
    prepare,
    tool_list,
)

MODES = ("off", "read", "act")
METHODS = frozenset({"initialize", "notifications/initialized", "ping", "tools/list", "tools/call"})
BAD_OUTCOMES = frozenset({"refused", "busy", "invalid", "over_budget"})
READ_ONLY = "This instance lets Volrix chat read only."
READ_NOTE = " This instance lets Volrix chat read only: every tool listed here only looks."
ACT_NOTE = " The user approves each action in Volrix chat first."
SECRET_WORDS = frozenset(
    {"password", "secret", "token", "credential", "credentials", "apikey", "pin", "mpin", "totp", "otp"}
)
MAX_SUMMARY = 200
MAX_DETAIL = 200


@dataclass
class Answer:
    reply: dict[str, Any] | None
    method: str
    tool: str = ""
    summary: str = ""
    outcome: str = "ok"
    detail: str = ""


def visible(app: Any, mode: str) -> list[dict[str, Any]]:
    tools = tool_list(app)
    return [tool for tool in tools if looks_only(tool)] if mode == "read" else tools


def catalog(app: Any, mode: str) -> discovery.Catalog:
    view = "read" if mode == "read" else "act"
    return discovery.cached(app, f"chat:{view}", lambda: visible(app, view))


def catalog_text(app: Any) -> str:
    return json.dumps(visible(app, "act"), indent=2, ensure_ascii=False) + "\n"


def _secret(key: str) -> bool:
    lowered = key.lower()
    if lowered.endswith("_id"):
        return False
    return "api_key" in lowered or bool(SECRET_WORDS & set(re.split(r"[^a-z0-9]+", lowered)))


def _redacted(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: "•••" if _secret(str(k)) else _redacted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redacted(item) for item in value]
    return value


def summary(arguments: Any) -> str:
    if not arguments:
        return ""
    text = json.dumps(_redacted(arguments), default=str, ensure_ascii=False, separators=(",", ":"))
    return text if len(text) <= MAX_SUMMARY else text[: MAX_SUMMARY - 1] + "…"


def _refused(id_: Any, text: str) -> dict[str, Any]:
    return _result(id_, {"content": [{"type": "text", "text": text}], "isError": True})


def _first_text(result: Any) -> str:
    content = result.get("content") if isinstance(result, dict) else None
    if isinstance(content, list) and content and isinstance(content[0], dict):
        text = str(content[0].get("text") or "")
        return text if len(text) <= MAX_DETAIL else text[: MAX_DETAIL - 1] + "…"
    return ""


def audited(found: Answer, ask_id: Any) -> bool:
    return found.method == "tools/call" and ask_id is not None and found.tool not in discovery.NAMES


def describe(message: Any) -> Answer:
    if not isinstance(message, dict):
        return Answer(None, "", outcome="invalid")
    method = str(message.get("method") or "")[:64]
    if method != "tools/call":
        return Answer(None, method)
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    return Answer(None, method, str(params.get("name") or "")[:100], summary(params.get("arguments") or {}))


def changes(
    app: Any, mode: str, message: Any, prepared: list[Prepared] | None = None
) -> bool:
    if mode != "act" or not isinstance(message, dict) or message.get("method") != "tools/call":
        return False
    if message.get("id") is None:
        return False
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    name = str(params.get("name") or "")
    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict) or name in discovery.NAMES:
        return False
    ready = prepare(app, name, arguments)
    if isinstance(ready, Prepared):
        if prepared is not None:
            prepared.append(ready)
        return not ready.read_only
    return False


async def answer(
    app: Any, mode: str, message: Any, *, prepared: Prepared | None = None
) -> Answer:
    if not isinstance(message, dict):
        return Answer(_error(None, -32600, "Invalid request."), "", outcome="invalid")
    method = str(message.get("method") or "")
    id_ = message.get("id")
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    if method not in METHODS:
        reply = None if id_ is None else _error(id_, -32601, f"Method {method} isn't supported.")
        return Answer(reply, method[:64], outcome="unsupported")
    caller = Caller(app, owner=True)
    if method == "tools/list":
        if id_ is None:
            return Answer(None, method)
        reply = listed(id_, catalog(app, mode), params)
        return Answer(reply, method, outcome="invalid" if "error" in reply else "ok")
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        brief = summary(arguments)
        if id_ is None:
            return Answer(None, method, name[:100], brief, "ignored")
        if not isinstance(arguments, dict):
            text = "arguments must be an object."
            return Answer(_error(id_, -32602, text), method, name, brief, "invalid", text)
        if mode != "act":
            schema = catalog(app, "act").by_name.get(name)
            if schema is not None and not looks_only(schema):
                return Answer(_refused(id_, READ_ONLY), method, name, brief, "refused", READ_ONLY)
        if name in discovery.NAMES:
            result = discovery.call(catalog(app, mode), name, arguments)
            outcome = "invalid" if result["isError"] else "ok"
            return Answer(_result(id_, result), method, name, brief, outcome, _first_text(result) if result["isError"] else "")
        ready: Prepared | str = prepared if prepared is not None else prepare(app, name, arguments)
        if isinstance(ready, str):
            return Answer(_refused(id_, ready), method, name, brief, "invalid", ready[:MAX_DETAIL])
        result = await execute_prepared(caller, ready)
        reply = _result(id_, result)
        if result.get("isError"):
            return Answer(reply, method, name, brief, "error", _first_text(result))
        return Answer(reply, method, name, brief)
    reply = await handle(caller, message)
    if method in ("initialize", "ping") and reply is not None and "result" in reply:
        result = {**reply["result"], "_meta": discovery.meta(catalog(app, mode))}
        if method == "initialize":
            result["instructions"] = result.get("instructions", "") + (READ_NOTE if mode == "read" else ACT_NOTE)
        reply = {**reply, "result": result}
    return Answer(reply, method)
