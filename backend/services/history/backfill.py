from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from core.marketdata.history import BACKFILL_NO_ACCOUNT
from core.scheduling.market_calendar import IST

from ...database.session import SessionLocal
from ...database.updates import load_setting, save_setting
from ..updates import post_update

log = logging.getLogger("volrix.history.backfill")

STATUS_KEY = "history_status"
KEEP = 20
WARNING_COOLDOWN = 3600
NO_ACCOUNT = BACKFILL_NO_ACCOUNT


def _count(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def clock(value: Any) -> str:
    try:
        return datetime.fromtimestamp(int(value) / 1000, IST).strftime("%H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


def windows_text(windows: Any) -> str:
    if not isinstance(windows, dict):
        return ""
    return ", ".join(
        f"{exchange} {clock(span[0])}–{clock(span[1])}" for exchange, span in sorted(windows.items())
    )


def problems(summary: dict[str, Any]) -> list[str]:
    out = []
    state = str(summary.get("state") or "")
    if state == "failed":
        out.append(str(summary.get("message") or "The backfill failed."))
    failed = _count(summary.get("failed"))
    if failed:
        out.append(f"{failed:,} instrument(s) couldn't be fetched.")
    reasons = summary.get("skipped_reasons") if isinstance(summary.get("skipped_reasons"), dict) else {}
    unlisted = _count(reasons.get(NO_ACCOUNT))
    if unlisted:
        out.append(f"{unlisted:,} instrument(s) have no logged-in account to download from.")
    return out


async def record(summary: dict[str, Any]) -> None:
    rows = _count(summary.get("rows"))
    done = _count(summary.get("done"))
    async with SessionLocal() as db:
        current = await load_setting(db, STATUS_KEY)
        backfills = [summary, *[b for b in current.get("backfills") or [] if isinstance(b, dict)]][:KEEP]
        await save_setting(db, STATUS_KEY, {**current, "backfills": backfills})
        if rows > 0:
            accounts = [a for a in summary.get("accounts") or [] if isinstance(a, dict) and a.get("rows")]
            lines = [f"Window: {windows_text(summary.get('windows'))}"]
            lines += [f"{a.get('label')}: {_count(a.get('rows')):,} candles fetched" for a in accounts]
            lines.append(
                f"{_count(summary.get('filled')):,} minutes filled, {_count(summary.get('replaced')):,} replaced "
                f"in {summary.get('seconds')} s"
            )
            await post_update(
                db,
                level="info",
                category="history",
                title=f"Today's candles backfilled: {done:,} instruments",
                message="\n".join(lines),
            )
        found = problems(summary)
        if found:
            errors = [e for e in summary.get("errors") or [] if isinstance(e, dict)]
            details = [f"{e.get('symbol') or e.get('key')}: {e.get('message')}" for e in errors[:10]]
            skipped = [
                s for s in summary.get("unplanned") or [] if isinstance(s, list) and s[1:] == [NO_ACCOUNT]
            ]
            details += [f"{s[0]}: {s[1]}" for s in skipped[:5]]
            await post_update(
                db,
                level="warning",
                category="history",
                title=f"Today's candles not fully backfilled: {found[0].rstrip('.')}",
                message="\n".join([*found[1:], *details]),
                dedupe_key=f"history:backfill:{found[0]}"[:160],
                cooldown=WARNING_COOLDOWN,
            )
        await db.commit()


async def finished(payload: dict[str, Any]) -> dict[str, Any]:
    await record(payload)
    return {"ok": True}


async def recent(db) -> list[dict[str, Any]]:
    value = await load_setting(db, STATUS_KEY)
    await db.commit()
    return [b for b in value.get("backfills") or [] if isinstance(b, dict)]
