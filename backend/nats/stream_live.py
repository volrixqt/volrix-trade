from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from fastapi import Request

from core.marketdata import plan as plans
from core.messaging.messaging import MARKET_DATA_SETTINGS, STREAM_PLAN, decode, encode
from core.scheduling.market_calendar import IST
from core.security.signing import require

from ..database.session import SessionLocal
from ..services.streams.stream_live_candles import (
    CANDLES_DIR,
    GREEKS_DIR,
    candles_dir,
    persist_day,
    persist_greeks,
)
from ..services.streams.stream_live_plan import stream_plan
from ..services.streams.stream_live_settings import market_data_settings
from ..services.updates import post_update

log = logging.getLogger("volrix.streams.live")


async def serve(app, nc) -> None:
    async def on_plan(message) -> None:
        try:
            data = decode(message.data)
            keep = [str(k) for k in data.get("keep") or [] if isinstance(k, str)]
            reply = await stream_plan(
                app, bool(data.get("quotes", True)), keep, bool(data.get("round_the_clock"))
            )
        except Exception as exc:
            log.exception("Couldn't build the stream plan")
            reply = {"ok": False, "error": f"The stream plan failed ({type(exc).__name__})."}
        await message.respond(plans.pack(reply))

    async def on_settings(message) -> None:
        try:
            reply = {"ok": True, "settings": (await market_data_settings()).to_dict()}
        except Exception as exc:
            log.exception("Couldn't read the market-data settings")
            reply = {"ok": False, "error": type(exc).__name__}
        await message.respond(encode(reply))

    universes = getattr(app.state, "universes", None)
    if universes is not None and universes.publish is None:
        universes.publish = app.state.messaging.publish
    await nc.subscribe(STREAM_PLAN, cb=require(on_plan))
    await nc.subscribe(MARKET_DATA_SETTINGS, cb=require(on_settings))


async def _ask(request: Request, subject: str, payload: dict, wait: float = 2.0) -> dict | None:
    return await request.app.state.messaging.request(subject, payload, wait=wait)


async def handle_persist(app, message) -> None:
    payload = decode(message.data)
    value = await market_data_settings()
    if not value.keep_candles:
        log.info("Keep minute candles is off; nothing to save")
        await message.ack()
        return
    redis = getattr(app.state, "redis", None)
    if redis is None:
        log.warning("Redis isn't configured; can't save candles")
        await message.ack()
        return
    try:
        day = date.fromisoformat(str(payload["day"])) if payload.get("day") else None
    except ValueError:
        day = None
    day = day or datetime.now(IST).date() - timedelta(days=1)
    if payload.get("only_if_stale") and (candles_dir() / f"{day.isoformat()}.parquet").is_file():
        await message.ack()
        return
    count = await persist_day(redis, day)
    greeks = await persist_greeks(redis, day)
    log.info("Saved %d minute candles and %d Greeks rows for %s", count, greeks, day)
    if count:
        text = f"{count:,} candles in {CANDLES_DIR}/1m/{day.isoformat()}.parquet"
        if greeks:
            text += f"\n{greeks:,} Greeks rows in {GREEKS_DIR}/1m/{day.isoformat()}.parquet"
        async with SessionLocal() as db:
            await post_update(
                db,
                level="info",
                category="streams",
                title=f"Minute candles saved for {day.strftime('%d %b %Y')}",
                message=text,
                dedupe_key=f"candles:{day.isoformat()}",
            )
            await db.commit()
    await message.ack()
