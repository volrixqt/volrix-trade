from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


def controls_key(strategy_id: int | str) -> str:
    return f"strategy:controls:{strategy_id}"


@dataclass(frozen=True)
class Controls:
    accounts: list[dict[str, Any]] = field(default_factory=list)
    mode: str = ""
    paused: bool = False
    autorun: bool = True


def pack(controls: Controls) -> dict[str, str]:
    return {
        "accounts": json.dumps(controls.accounts, separators=(",", ":")),
        "mode": controls.mode,
        "paused": "1" if controls.paused else "0",
        "autorun": "1" if controls.autorun else "0",
    }


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def unpack(raw: dict[Any, Any] | None) -> Controls | None:
    if not raw:
        return None
    values = {_text(k): _text(v) for k, v in raw.items()}
    try:
        accounts = json.loads(values.get("accounts") or "[]")
    except ValueError:
        return None
    if not isinstance(accounts, list):
        return None
    clean = []
    for item in accounts:
        if not isinstance(item, dict):
            continue
        try:
            account_id = int(item["account_id"])
            multiplier = max(1, int(item.get("multiplier") or 1))
        except (KeyError, TypeError, ValueError):
            continue
        entry: dict[str, Any] = {"account_id": account_id, "multiplier": multiplier}
        if item.get("leverage"):
            entry["leverage"] = str(item["leverage"])
        clean.append(entry)
    mode = values.get("mode") or ""
    return Controls(
        accounts=clean,
        mode=mode if mode in ("paper", "live") else "",
        paused=values.get("paused") == "1",
        autorun=values.get("autorun") != "0",
    )
