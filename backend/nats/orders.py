from __future__ import annotations

import asyncio
import logging

from fastapi import FastAPI
from nats.js.api import AckPolicy, ConsumerConfig
from sqlalchemy.exc import OperationalError

from core.messaging.messaging import (
    ACCOUNT_ACCESS,
    OPEN_ORDERS,
    ORDER_EVENTS_STREAM,
    decode,
    encode,
    ensure_order_streams,
)
from core.security import access
from core.security.signing import require

from ..database.session import ReadSessionLocal, SessionLocal, utcnow
from ..services.trading.orders_engine import account_access, open_orders
from ..services.trading.orders_events import MissingParent, has_unreceived, settle_unreceived, store_event
from .batches import consume

log = logging.getLogger("volrix.orders")

CONSUMER = "backend-orders"
SETTLE_EVERY = 15.0


async def run(app: FastAPI) -> None:
    messaging = app.state.messaging
    while not messaging.connected:
        await asyncio.sleep(0.5)
    nc = messaging.nc
    js = nc.jetstream()
    while True:
        try:
            await ensure_order_streams(js)
            subscription = await messaging.pull_subscribe(
                js,
                "orders.event.>",
                durable=CONSUMER,
                stream=ORDER_EVENTS_STREAM,
                config=ConsumerConfig(ack_policy=AckPolicy.EXPLICIT, ack_wait=60, max_deliver=-1),
            )
            break
        except Exception:
            log.warning("JetStream not ready for orders; retrying", exc_info=True)
            await asyncio.sleep(3)
    app.state.order_events = subscription

    async def on_access(message) -> None:
        request = decode(message.data)
        await message.respond(encode(access.seal(await account_access(app, request), request)))

    async def on_open(message) -> None:
        reply = await open_orders(subscription)
        await message.respond(encode(reply))
        if reply["ignored"] and await caught_up(app):
            await settle_now(reply["ignored"])

    await nc.subscribe(ACCOUNT_ACCESS, cb=require(on_access))
    await nc.subscribe(OPEN_ORDERS, cb=require(on_open))
    log.info("Storing order events and answering the engine")
    await consume(subscription, store_event, "order", retry=(MissingParent, OperationalError), retry_delay=2, signed=True)


async def settle_now(intent_ids: list[str]) -> None:
    try:
        async with SessionLocal() as db:
            await settle_unreceived(db, utcnow(), intent_ids)
            await db.commit()
        log.warning("Marked %d order(s) placed while the engine was down as rejected", len(intent_ids))
    except Exception:
        log.exception("Couldn't mark the orders placed while the engine was down")


async def caught_up(app: FastAPI) -> bool:
    subscription = getattr(app.state, "order_events", None)
    if subscription is None:
        return False
    try:
        info = await subscription.consumer_info()
    except Exception:
        return False
    return not info.num_pending and not info.num_ack_pending


async def settle(app: FastAPI) -> None:
    while True:
        await asyncio.sleep(SETTLE_EVERY)
        try:
            now = utcnow()
            async with ReadSessionLocal() as db:
                pending = await has_unreceived(db, now)
            if not pending or not await caught_up(app):
                continue
            async with SessionLocal() as db:
                if await settle_unreceived(db, utcnow()):
                    log.warning("Marked orders the engine never received as rejected")
                await db.commit()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Couldn't settle orders the engine didn't confirm")
