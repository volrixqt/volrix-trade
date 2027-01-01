from __future__ import annotations

import asyncio
import gc
import logging
import time
from typing import Any

import nats
import nats.errors

from core.marketdata.codec import CodecError, decode_candles, tick_body
from core.messaging.messaging import decode, encode, fetch_ready, pending_after
from core.security import signing
from core.trading.position_check import KEY as POSITION_CHECK_KEY

from ..config.manager import NEW_LEG_OPS
from ..config.nats import (
    FETCH_BATCH,
    FETCH_TIMEOUT,
    HAND_OVER_YIELDS,
    PRICE_KEYS,
    SEED_TIMEOUT,
    SYNC_SETTLE,
    UNORDERED_OPS,
)
from ..database.prices import price_from_redis

log = logging.getLogger("volrix.legs")


class HandlersMixin:
    async def seed_prices(self, request: dict[str, Any]) -> None:
        if self.redis is None:
            return
        manager = self.manager
        missing = [key for key, _label in manager.keys_for(request) if manager.last(key) is None]
        keys = list(dict.fromkeys(missing + manager.closes_wanted(request)))
        if not keys:
            return
        results = await asyncio.gather(
            *(asyncio.wait_for(price_from_redis(self.redis, key), SEED_TIMEOUT) for key in keys),
            return_exceptions=True,
        )
        for key, found in zip(keys, results, strict=True):
            if isinstance(found, BaseException):
                log.warning("Couldn't read the last close of %s from Redis (%s)", key, type(found).__name__)
            elif found is not None:
                manager.seed_price(key, found[0], found[1])
                manager.seed_close(key, found[0], found[1])

    async def seed_marks(self) -> None:
        if self.redis is None:
            return
        keys = self.manager.unmarked()
        results = await asyncio.gather(
            *(asyncio.wait_for(price_from_redis(self.redis, key), SEED_TIMEOUT) for key in keys),
            return_exceptions=True,
        )
        for key, found in zip(keys, results, strict=True):
            if isinstance(found, BaseException):
                log.warning("Couldn't read the last price of %s from Redis (%s)", key, type(found).__name__)
            elif found is not None:
                self.manager.marks[key] = found[0]

    async def settled(self, strategy_id: str | None = None) -> None:
        if self.subscription is None:
            return
        if self.idle and not self.manager.in_flight(strategy_id):
            return
        if await self._caught_up():
            return
        waiter = asyncio.get_running_loop().create_future()
        self.waiters.append(waiter)
        try:
            await asyncio.wait_for(waiter, SYNC_SETTLE)
        except TimeoutError:
            pass

    async def _caught_up(self) -> bool:
        if self.checking is None or self.checking.done():
            self.checking = asyncio.ensure_future(self._ask_consumer())
        return await asyncio.shield(self.checking)

    async def _ask_consumer(self) -> bool:
        try:
            info = await self.subscription.consumer_info()
        except Exception:
            return False
        return not info.num_pending and not info.num_ack_pending

    def _release(self) -> None:
        waiters, self.waiters = self.waiters, []
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(None)

    def rpc_strategy(self, request: dict[str, Any]) -> str | None:
        op = request.get("op")
        if op in UNORDERED_OPS:
            return None
        if op == "add":
            leg = request.get("leg")
            found = leg.get("strategy_id") if isinstance(leg, dict) else None
        else:
            found = request.get("strategy_id")
            if not found:
                leg = self.manager.legs.get(str(request.get("uid") or ""))
                found = leg.strategy_id if leg is not None else None
        return str(found) if found else None

    async def on_rpc(self, message) -> None:
        try:
            request = decode(message.data)
        except Exception:
            request = {}
        key = self.rpc_strategy(request) if isinstance(request, dict) else None
        before = self.rpc_chain.get(key) if key else None
        done = asyncio.get_running_loop().create_future()
        if key:
            self.rpc_chain[key] = done
        task = asyncio.create_task(self.handle_rpc(message, before=before, done=done, key=key))
        self.handling.add(task)
        task.add_done_callback(self.handling.discard)
        task.add_done_callback(lambda _task: self._release_rpc(key, done))

    def _release_rpc(self, key: str | None, done: asyncio.Future) -> None:
        if not done.done():
            done.set_result(None)
        if key and self.rpc_chain.get(key) is done:
            del self.rpc_chain[key]

    async def handle_rpc(
        self,
        message,
        *,
        before: asyncio.Future | None = None,
        done: asyncio.Future | None = None,
        key: str | None = None,
    ) -> None:
        arrived = time.perf_counter()
        held = False
        try:
            request = decode(message.data)
            op = request.get("op")
            if op in NEW_LEG_OPS:
                held = self.hold_gc()
            refused = None
            if self.guard is None:
                problem = None
            elif op == "add_many":
                problem, refused = await self.guard.check_many(message, request)
            else:
                problem = await self.guard.check(message, request)
            if problem is not None:
                reply = {"ok": False, "error": problem}
            else:
                checked = time.perf_counter()
                if op in NEW_LEG_OPS:
                    await self.seed_prices(request)
                elif op == "sync":
                    await self.settled(str(request.get("strategy_id") or ""))
                seeded = time.perf_counter()
                if before is not None:
                    await asyncio.shield(before)
                if op in NEW_LEG_OPS:
                    waited = time.perf_counter()
                    intents = self.manager.intents
                    decided = self.manager.decide(request, refused)
                    queued = time.perf_counter()
                    intents = self.manager.intents - intents
                    watched = self.publisher.watch() if intents else None
                    for _ in range(HAND_OVER_YIELDS):
                        await asyncio.sleep(0)
                    reply = self.manager.finish(decided)
                    if watched is not None:
                        self._time_entry(
                            request, reply, intents, (arrived, checked, seeded, waited, queued), watched
                        )
                else:
                    reply = self.manager.rpc(request, refused)
        except Exception as exc:
            log.exception("legs.rpc failed")
            reply = {"ok": False, "error": f"The leg handler failed ({type(exc).__name__})."}
        except BaseException:
            if held:
                self.release_gc()
            raise
        finally:
            if done is not None:
                self._release_rpc(key, done)
        try:
            await self._respond(message, reply)
        finally:
            if held:
                self.release_gc()

    def hold_gc(self) -> bool:
        if self.gc_holds == 0:
            self.gc_was_enabled = gc.isenabled()
            gc.disable()
        self.gc_holds += 1
        return True

    def release_gc(self) -> None:
        self.gc_holds -= 1
        if self.gc_holds == 0 and self.gc_was_enabled:
            gc.enable()

    def _time_entry(
        self,
        request: dict[str, Any],
        reply: dict[str, Any],
        intents: int,
        times: tuple[float, float, float, float, float],
        watched: tuple[asyncio.Future, asyncio.Future],
    ) -> None:
        arrived, checked, seeded, waited, queued = times
        handed, stored = watched
        results = reply.get("results") if isinstance(reply.get("results"), list) else [reply]
        added = sum(1 for result in results if isinstance(result, dict) and result.get("ok"))

        def done(_future) -> None:
            log.info(
                "legs.rpc %s (strategy %s): %d leg(s) added, %d order intent(s) queued %.1f ms after the "
                "request arrived (guard %.1f ms, prices %.1f ms, earlier request %.1f ms, decided in %.1f ms), "
                "handed to NATS at %.1f ms, stored at %.1f ms",
                request.get("op"),
                self.rpc_strategy(request) or "?",
                added,
                intents,
                (queued - arrived) * 1000,
                (checked - arrived) * 1000,
                (seeded - checked) * 1000,
                (waited - seeded) * 1000,
                (queued - waited) * 1000,
                (handed.result() - arrived) * 1000 if handed.done() else -1.0,
                (stored.result() - arrived) * 1000,
            )

        stored.add_done_callback(done)

    async def _respond(self, message, reply: dict[str, Any]) -> None:
        try:
            await message.respond(encode(reply))
        except Exception:
            log.warning("Couldn't answer a legs.rpc request")

    async def on_status(self, message) -> None:
        status = self.manager.status()
        status["queued"] = self.publisher.queue.qsize()
        status["dropped"] = self.dropped
        status["handling"] = len(self.handling)
        status["publish_retries"] = self.publisher.retries
        status["recovered_from"] = self.recovered_from
        status["held"] = sorted(self.held)
        await message.respond(encode(status))

    async def on_prices(self, message) -> None:
        keys = decode(message.data).get("keys")
        wanted = [str(key) for key in keys[:PRICE_KEYS] if key] if isinstance(keys, list) else []
        await self._respond(
            message,
            {
                "ok": True,
                "prices": self.manager.prices_for(wanted),
                "quotes": self.manager.quotes_for(wanted),
            },
        )

    async def on_ticks(self, message) -> None:
        try:
            body = tick_body(message.data)
        except CodecError:
            self.dropped += 1
            return
        try:
            self.manager.on_tick_body(body)
        except Exception:
            log.exception("Tick batch on %s failed", message.subject)

    async def on_bars(self, message) -> None:
        try:
            candles = decode_candles(message.data)
        except CodecError:
            self.dropped += 1
            return
        try:
            self.manager.on_bars(candles)
        except Exception:
            log.exception("Candle batch on %s failed", message.subject)

    async def on_settings(self, message) -> None:
        try:
            key = decode(message.data).get("key")
        except Exception:
            key = None
        if key in (None, POSITION_CHECK_KEY):
            await self.load_position_check()

    async def on_calendar(self, _message) -> None:
        await self.load_calendar()

    async def consume(self, stop: asyncio.Event) -> None:
        pending = 0
        while not stop.is_set():
            try:
                messages = await fetch_ready(self.subscription, FETCH_BATCH, FETCH_TIMEOUT, pending=pending)
            except nats.errors.TimeoutError:
                pending = 0
                self.idle = True
                self._release()
                continue
            except asyncio.CancelledError:
                raise
            except Exception:
                pending = 0
                self.idle = False
                await asyncio.sleep(1)
                continue
            self.idle = False
            for message in messages:
                try:
                    if signing.accepted_or_older(message, "order event"):
                        self.manager.on_order_event(decode(message.data))
                    else:
                        log.warning("Ignored an unsigned order event on %s", message.subject)
                except Exception:
                    log.exception("Order event on %s failed", message.subject)
                try:
                    await message.ack()
                except Exception:
                    log.warning("Couldn't ack an order event")
            pending = pending_after(messages)
            if not pending:
                self.idle = True
                self._release()
