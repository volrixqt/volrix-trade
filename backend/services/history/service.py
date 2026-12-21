from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI

from core.messaging.messaging import (
    HISTORY_BACKFILL_FINISHED,
    HISTORY_FINISHED,
    HISTORY_INPUTS,
    HISTORY_UPDATED,
    decode,
    encode,
)
from core.security.signing import require

from ...database.session import SessionLocal, utcnow
from ...database.updates import load_setting, save_setting
from ..updates import post_update
from . import backfill as backfills
from .inputs import plan_inputs

log = logging.getLogger("volrix.history")

STATUS_KEY = "history_status"
WARNING_COOLDOWN = 3600
MARKETS = ("nse_bse", "mcx")


def market_of(reason: Any) -> str:
    text = str(reason or "")
    return next((m for m in MARKETS if m in text), "other")


def _count(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


async def record(app: FastAPI, summary: dict[str, Any]) -> None:
    state = str(summary.get("state") or "")
    items, done, failed, rows = (_count(summary.get(k)) for k in ("items", "done", "failed", "rows"))
    async with SessionLocal() as db:
        current = await load_setting(db, STATUS_KEY)
        successful = dict(current.get("successful") or {})
        if state == "done" and not failed:
            successful[market_of(summary.get("reason"))] = summary
        await save_setting(db, STATUS_KEY, {**current, "last": summary, "successful": successful})
        daily = summary.get("daily") if isinstance(summary.get("daily"), dict) else {}
        daily_items, daily_done, daily_failed, daily_rows = (
            _count(daily.get(k)) for k in ("items", "done", "failed", "rows")
        )
        if rows > 0 or daily_rows > 0:
            accounts = [a for a in summary.get("accounts") or [] if isinstance(a, dict) and a.get("rows")]
            lines = [f"{a.get('label')}: {_count(a.get('rows')):,} candles" for a in accounts]
            if daily_rows:
                lines.append(f"Daily candles: {daily_rows:,} bars for {daily_done:,} instruments")
            title = (
                f"History updated: {rows:,} candles for {done:,} instruments"
                if rows > 0
                else f"History updated: {daily_rows:,} daily bars for {daily_done:,} instruments"
            )
            await post_update(db, level="info", category="history", title=title, message="\n".join(lines))
        if daily_failed:
            errors = [e for e in daily.get("errors") or [] if isinstance(e, dict)]
            details = [f"{e.get('symbol') or e.get('key')}: {e.get('message')}" for e in errors[:10]]
            first = errors[0].get("message") if errors else ""
            await post_update(
                db,
                level="warning",
                category="history",
                title=f"Daily candles: {daily_failed:,} of {daily_items:,} downloads failed",
                message="\n".join(details),
                dedupe_key=f"history:daily:{first}"[:160],
                cooldown=WARNING_COOLDOWN,
            )
        problem = None
        if state == "failed":
            problem = summary.get("message") or "The history download failed."
        elif items and failed:
            problem = f"{failed:,} of {items:,} downloads failed."
        elif items and not done and state == "done":
            problem = "Nothing could be downloaded."
        if problem:
            errors = [e for e in summary.get("errors") or [] if isinstance(e, dict)]
            details = [f"{e.get('symbol') or e.get('key')}: {e.get('message')}" for e in errors[:10]]
            first = errors[0].get("message") if errors else ""
            await post_update(
                db,
                level="warning",
                category="history",
                title=f"History download: {str(problem).rstrip('.')}",
                message="\n".join(details),
                dedupe_key=f"history:{state}:{first or problem}"[:160],
                cooldown=WARNING_COOLDOWN,
            )
        await db.commit()


async def last_status() -> dict[str, Any]:
    async with SessionLocal() as db:
        value = await load_setting(db, STATUS_KEY)
        await db.commit()
    return value


async def finished(app: FastAPI, payload: dict[str, Any]) -> dict[str, Any]:
    await record(app, payload)
    await app.state.messaging.publish(
        HISTORY_UPDATED, {"run": payload.get("run"), "at": utcnow().isoformat(timespec="seconds")}
    )
    return {"ok": True}


async def serve(app: FastAPI, nc) -> None:
    async def on_inputs(message) -> None:
        try:
            reply = await plan_inputs()
        except Exception as exc:
            log.exception("Couldn't read the history plan inputs")
            reply = {"ok": False, "error": f"The plan inputs couldn't be read ({type(exc).__name__})."}
        await message.respond(encode(reply))

    async def on_finished(message) -> None:
        try:
            reply = await finished(app, decode(message.data))
        except Exception as exc:
            log.exception("Couldn't record the history run")
            reply = {"ok": False, "error": type(exc).__name__}
        await message.respond(encode(reply))

    async def on_backfill_finished(message) -> None:
        try:
            reply = await backfills.finished(decode(message.data))
        except Exception as exc:
            log.exception("Couldn't record the backfill")
            reply = {"ok": False, "error": type(exc).__name__}
        await message.respond(encode(reply))

    await nc.subscribe(HISTORY_INPUTS, cb=require(on_inputs))
    await nc.subscribe(HISTORY_FINISHED, cb=require(on_finished))
    await nc.subscribe(HISTORY_BACKFILL_FINISHED, cb=require(on_backfill_finished))
