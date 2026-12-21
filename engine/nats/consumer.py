from __future__ import annotations

import asyncio
import logging
import os
import signal
import time
from pathlib import Path

import nats.errors
from nats.js.api import AckPolicy, ConsumerConfig

from core.messaging.messaging import (
    ACCOUNTS_UPDATED,
    ENGINE_BOOK,
    INSTRUMENTS_UPDATED,
    ORDER_COMMANDS_STREAM,
    decode,
    ensure_order_streams,
    ensure_updates_stream,
    fetch_ready,
    nats_url,
    pending_after,
)
from core.security import signing
from core.system.process import answer

from ..brokers.adapters import adapters, routed_adapter
from ..database.instruments import InstrumentHolder
from ..orders.core import Engine
from .connection import _connect
from .credentials import NatsCredentials
from .handlers import book_handler, command_stamp, engine_figures, handle_command
from .publisher import Publisher, _flush
from .requests import _open_orders, live_touch

log = logging.getLogger("volrix.engine")

HEARTBEAT = Path("/tmp/engine-heartbeat")
CHECK_EVERY = 1.0
BATCH = 10


async def reload(master: InstrumentHolder) -> None:
    try:
        await master.load()
    except Exception:
        log.exception("Reloading the instrument files failed; trying again in %.0f s", CHECK_EVERY)


async def warm_lookups(master: InstrumentHolder, keys: list[str]) -> None:
    try:
        await master.warm(keys)
    except Exception:
        log.exception("Warming the instrument lookups failed; they are read when an order needs them")


async def run(stop: asyncio.Event) -> None:
    url = nats_url()
    if not url:
        raise SystemExit("NATS_URL is empty; the engine needs NATS.")
    headroom = float(os.environ.get("ENGINE_RATE_HEADROOM", "0.85"))
    master = InstrumentHolder(os.environ.get("DATA_DIR", "data"))
    await master.load()

    sources: list[NatsCredentials] = []

    async def reconnected() -> None:
        for source in sources:
            source.forget_all()
        log.info("Reconnected to NATS: account sessions are read again on their next order")

    nc = await _connect(url, reconnected)
    signing.install(nc)
    js = nc.jetstream()
    while True:
        try:
            await ensure_order_streams(js)
            await ensure_updates_stream(js)
            break
        except Exception:
            log.warning("JetStream not ready; retrying")
            await asyncio.sleep(3)

    publisher = Publisher()
    publisher.js = js
    credentials = NatsCredentials(nc)
    sources.append(credentials)
    engine = Engine(
        adapters=adapters(nc),
        credentials=credentials,
        publish=publisher,
        master=master,
        headroom=headroom,
        alert=publisher.alert,
        routed=routed_adapter,
        touch=live_touch(nc),
    )
    publishing = asyncio.create_task(publisher.run(), name="publish")

    async def on_accounts(message) -> None:
        if not signing.accepted(message, signing.MAX_AGE, "account change"):
            log.warning("Ignored an unsigned account change on %s", message.subject)
            return
        account_id = decode(message.data).get("account_id")
        if account_id is None:
            credentials.forget_all()
            engine.book.cache.clear()
            engine.forget_leverage()
            warm = sorted(engine.warm_ids)
        else:
            credentials.invalidate(int(account_id))
            engine.book.forget(int(account_id))
            engine.forget_leverage(int(account_id))
            warm = [int(account_id)]
        for warm_id in warm:
            engine.warm_soon(warm_id)

    async def on_instruments(message) -> None:
        if not signing.accepted(message, signing.MAX_AGE, "instrument change"):
            log.warning("Ignored an unsigned instrument change on %s", message.subject)
            return
        await master.load(force=True)

    await nc.subscribe(ACCOUNTS_UPDATED, cb=on_accounts)
    await nc.subscribe(INSTRUMENTS_UPDATED, cb=on_instruments)
    await nc.subscribe(ENGINE_BOOK, cb=book_handler(engine))
    await answer(nc, "engine", lambda: engine_figures(engine))

    snapshot = await _open_orders(nc)
    resumed = engine.resume(
        snapshot.get("orders") or [], snapshot.get("intent_ids") or [], snapshot.get("modify_ids") or []
    )
    log.info(
        "Engine ready: %d open order(s) resumed, %d known intent ids", resumed, len(engine.known_intents)
    )
    for account_id in engine.active_accounts():
        engine.warm_soon(account_id)
    warming = asyncio.create_task(engine.keep_warm(), name="keep warm")
    lookups = asyncio.create_task(
        warm_lookups(master, [parent.request.instrument for parent in engine.parents.values()]),
        name="warm lookups",
    )

    subscription = await js.pull_subscribe(
        "orders.cmd.>",
        durable="engine",
        stream=ORDER_COMMANDS_STREAM,
        config=ConsumerConfig(ack_policy=AckPolicy.EXPLICIT, ack_wait=60, max_deliver=3),
    )
    pending = 0
    checked = 0.0
    reloading: asyncio.Task | None = None
    try:
        while not stop.is_set():
            now = time.monotonic()
            if now - checked >= CHECK_EVERY:
                checked = now
                HEARTBEAT.touch()
                if (reloading is None or reloading.done()) and master.stale():
                    reloading = asyncio.create_task(reload(master), name="instruments")
            try:
                messages = await fetch_ready(subscription, BATCH, 1, pending=pending)
            except nats.errors.TimeoutError:
                pending = 0
                continue
            except Exception:
                pending = 0
                await asyncio.sleep(1)
                continue
            pending = pending_after(messages)
            for message in messages:
                data = decode(message.data)
                signed, signed_at = command_stamp(message, data, publisher)
                if not signed:
                    await message.ack()
                    continue
                try:
                    await handle_command(engine, message, data, signed_at)
                except Exception:
                    log.exception("Order command on %s failed", message.subject)
                await message.ack()
            engine.forget_old()
    finally:
        warming.cancel()
        lookups.cancel()
        if reloading is not None:
            reloading.cancel()
        await engine.close()
        try:
            await asyncio.wait_for(_flush(publisher), 3)
        except TimeoutError:
            log.warning("Stopped with %d order event(s) unpublished", publisher.queue.qsize())
        publishing.cancel()
        try:
            await asyncio.wait_for(nc.close(), 3)
        except TimeoutError:
            pass
        master.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    async def _main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await run(stop)

    asyncio.run(_main())
