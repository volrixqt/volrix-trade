from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import HTTPException, Request, status
from fastapi.responses import StreamingResponse

from ...database import monitor as queries
from ...database.session import Db, ReadSessionLocal
from ...database.updates import load_setting, save_setting
from ...schemas.monitor import ConfirmIn, EntriesIn, PinsIn, PinsOut
from ...schemas.strategy_controls import BulkIn
from ..strategies.strategy_controls import bulk, pause_all
from ..updates import post_update
from . import summary
from .exits import exit_legs

log = logging.getLogger("volrix.monitor")

STREAM_SECONDS = 1.5
HEARTBEAT_TICKS = 4
PINS_KEY = "dashboard_pinned_accounts"


async def _pins(db) -> PinsOut:
    stored = (await load_setting(db, PINS_KEY)).get("account_ids")
    wanted = [item for item in stored if isinstance(item, int)] if isinstance(stored, list) else []
    known = set(await queries.account_ids(db)) if wanted else set()
    return PinsOut(account_ids=[item for item in wanted if item in known])


async def read_pins(db: Db) -> PinsOut:
    pins = await _pins(db)
    await db.commit()
    return pins


async def save_pins(body: PinsIn, db: Db) -> PinsOut:
    wanted = list(dict.fromkeys(body.account_ids))
    known = set(await queries.account_ids(db)) if wanted else set()
    unknown = [item for item in wanted if item not in known]
    if unknown:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No broker account {', '.join(map(str, unknown))}")
    await save_setting(db, PINS_KEY, {"account_ids": wanted})
    await db.commit()
    return PinsOut(account_ids=wanted)


async def read_summary(request: Request, db: Db) -> dict[str, Any]:
    return await summary.build(request, db)


async def stream(request: Request, db: Db) -> StreamingResponse:
    await db.rollback()

    async def events():
        ticks = 0
        last = None
        while True:
            if await request.is_disconnected():
                break
            try:
                async with ReadSessionLocal() as db:
                    data = await summary.build(request, db)
                text = json.dumps(data, default=str, separators=(",", ":"))
                if text != last or ticks % HEARTBEAT_TICKS == 0:
                    yield f"event: summary\ndata: {text}\n\n"
                    last = text
            except Exception as exc:
                log.warning("Monitor stream update failed (%s)", type(exc).__name__)
                yield f"event: problem\ndata: {json.dumps({'error': type(exc).__name__})}\n\n"
            ticks += 1
            await asyncio.sleep(STREAM_SECONDS)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


async def pause_entries(body: EntriesIn, request: Request, db: Db) -> dict[str, Any]:
    changed = await pause_all(request, db, body.paused)
    return {"paused": body.paused, "changed": changed}


async def squareoff_account(account_id: int, request: Request, db: Db) -> dict[str, Any]:
    account = await queries.account_by_id(db, account_id)
    if account is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This account doesn't exist.")
    label = account.label
    result = await exit_legs(request, db, account_id)
    await post_update(
        db,
        level="warning",
        category="orders",
        title=f"Square off {label}: {result['sent']} of {result['requested']} exit(s) sent",
        message="; ".join(f"{f['uid']}: {f['error']}" for f in result["failed"])[:900],
    )
    await db.commit()
    return result


async def squareoff_everything(body: ConfirmIn, request: Request, db: Db) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, 'This exits every open leg on every account; send {"confirm": true}.'
        )
    paused = await pause_all(request, db, True)
    result = await exit_legs(request, db, None)
    message = f"New entries paused for {paused} running strateg{'y' if paused == 1 else 'ies'}."
    stopped: dict[str, Any] | None = None
    if body.stop_strategies:
        ids = list(await queries.running_strategy_ids(db))
        await db.commit()
        if ids:
            outcome = await bulk(BulkIn(action="stop", strategy_ids=ids), request, db)
            stopped = {
                "stopped": outcome.done,
                "failed": [item.model_dump() for item in outcome.results if item.outcome == "failed"],
            }
        else:
            stopped = {"stopped": 0, "failed": []}
        message += f" Stop sent for {stopped['stopped']} strateg{'y' if stopped['stopped'] == 1 else 'ies'}."
        if stopped["failed"]:
            message += " Not stopped: " + "; ".join(f"{f['name']}: {f['message']}" for f in stopped["failed"])
    await post_update(
        db,
        level="critical",
        category="orders",
        title=f"Square off everything: {result['sent']} of {result['requested']} exit(s) sent",
        message=message[:900],
    )
    await db.commit()
    return {**result, "paused": paused, **({"strategies": stopped} if stopped is not None else {})}
