from __future__ import annotations

import asyncio
import logging

import nats
import nats.errors

from core.messaging.messaging import (
    ACCOUNTS_UPDATED,
    CALENDAR_UPDATED,
    HISTORY_BACKFILL,
    HISTORY_CONTROL,
    HISTORY_STATUS,
    HISTORY_SYNC,
    INSTRUMENTS_UPDATED,
    JOBS_STREAM,
    SETTINGS_UPDATED,
    STREAMS_UPDATED,
    decode,
    encode,
    ensure_jobs_stream,
)
from core.security import signing
from core.system.process import answer

from ..config.control import (
    BACKFILL_ACK_WAIT,
    BACKFILL_DURABLE,
    BACKFILL_FETCH_WAIT,
    BACKFILL_HANDLERS,
    DEBOUNCE,
    DURABLE,
)

log = logging.getLogger("volrix.history")


class SubscriptionsMixin:
    async def subscribe(self) -> None:
        async def on_status(message) -> None:
            await message.respond(encode(self.status()))

        async def on_control(message) -> None:
            try:
                reply = await self.control(str(decode(message.data).get("action") or ""))
            except Exception as exc:
                log.exception("Control failed")
                reply = {"ok": False, "error": type(exc).__name__}
            await message.respond(encode(reply))

        async def on_calendar(_message) -> None:
            await self.fetch_calendar()

        async def on_streams(_message) -> None:
            self.trigger("selection changed", DEBOUNCE)

        async def on_settings(message) -> None:
            if decode(message.data).get("key") in (None, "market_data"):
                self.keeper.settings_changed()
                self.trigger("settings changed", DEBOUNCE)

        async def on_instruments(message) -> None:
            data = decode(message.data) if message.data else {}
            if isinstance(data, dict) and data.get("intraday") is True:
                return
            self.trigger("instruments updated", DEBOUNCE)

        async def on_accounts(message) -> None:
            account_id = decode(message.data).get("account_id")
            try:
                self.access.invalidate(int(account_id) if account_id is not None else None)
            except (TypeError, ValueError):
                self.access.invalidate()
            self.trigger("accounts changed", DEBOUNCE)

        await self.keeper.serve_reads()
        await self.nc.subscribe(HISTORY_STATUS, cb=on_status)
        await answer(self.nc, "history", self.figures)
        await self.nc.subscribe(HISTORY_CONTROL, cb=signing.require(on_control))
        await self.nc.subscribe(CALENDAR_UPDATED, cb=on_calendar)
        await self.nc.subscribe(STREAMS_UPDATED, cb=on_streams)
        await self.nc.subscribe(SETTINGS_UPDATED, cb=on_settings)
        await self.nc.subscribe(INSTRUMENTS_UPDATED, cb=on_instruments)
        await self.nc.subscribe(ACCOUNTS_UPDATED, cb=on_accounts)

    async def on_job(self, message) -> None:
        if not signing.accepted_or_older(message):
            log.warning("Ignored an unsigned job on %s", message.subject)
            await message.ack()
            return
        payload = decode(message.data)
        markets = payload.get("markets")
        self.trigger(f"schedule {markets}" if markets else "schedule")
        await message.ack()

    async def consume_backfills(self) -> None:
        from nats.js.api import AckPolicy, ConsumerConfig

        while True:
            try:
                await ensure_jobs_stream(self.js)
                subscription = await self.js.pull_subscribe(
                    HISTORY_BACKFILL,
                    durable=BACKFILL_DURABLE,
                    stream=JOBS_STREAM,
                    config=ConsumerConfig(
                        ack_policy=AckPolicy.EXPLICIT, ack_wait=BACKFILL_ACK_WAIT, max_deliver=3
                    ),
                )
                break
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("JetStream not ready for backfills; retrying", exc_info=True)
                await asyncio.sleep(5)
        log.info("Listening for %s", HISTORY_BACKFILL)
        handlers: set[asyncio.Task] = set()
        try:
            while True:
                if len(handlers) >= BACKFILL_HANDLERS:
                    await asyncio.wait(handlers, return_when=asyncio.FIRST_COMPLETED)
                    continue
                try:
                    messages = await subscription.fetch(1, timeout=BACKFILL_FETCH_WAIT)
                except nats.errors.TimeoutError:
                    continue
                except asyncio.CancelledError:
                    raise
                except Exception:
                    await asyncio.sleep(2)
                    continue
                for message in messages:
                    try:
                        pending = await subscription.consumer_info()
                        self.backfills.queued = max(int(pending.num_pending or 0), 0)
                    except Exception:
                        pass
                    handler = asyncio.create_task(self.handle_backfill(message), name="backfill request")
                    handlers.add(handler)
                    handler.add_done_callback(handlers.discard)
        finally:
            for handler in list(handlers):
                handler.cancel()

    async def handle_backfill(self, message) -> None:
        if not signing.accepted_or_older(message):
            log.warning("Ignored an unsigned job on %s", message.subject)
            await message.ack()
            return
        try:
            await self.backfill(decode(message.data), message.in_progress)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Couldn't handle %s", HISTORY_BACKFILL)
        try:
            await message.ack()
        except Exception:
            log.warning("Couldn't acknowledge a backfill request")

    async def consume(self) -> None:
        from nats.js.api import AckPolicy, ConsumerConfig

        while True:
            try:
                await ensure_jobs_stream(self.js)
                subscription = await self.js.pull_subscribe(
                    HISTORY_SYNC,
                    durable=DURABLE,
                    stream=JOBS_STREAM,
                    config=ConsumerConfig(ack_policy=AckPolicy.EXPLICIT, ack_wait=60, max_deliver=5),
                )
                break
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("JetStream not ready; retrying", exc_info=True)
                await asyncio.sleep(5)
        log.info("Listening for %s", HISTORY_SYNC)
        while True:
            try:
                messages = await subscription.fetch(1, timeout=30)
            except nats.errors.TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(2)
                continue
            for message in messages:
                try:
                    await self.on_job(message)
                except Exception:
                    log.exception("Couldn't handle %s", HISTORY_SYNC)
