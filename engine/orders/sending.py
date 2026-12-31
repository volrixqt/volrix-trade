from __future__ import annotations

import asyncio
import logging

from brokers.shared.base import BrokerError, BrokerUnreachable, RateLimited, SessionExpired, failure
from brokers.shared.capabilities import ORDERS
from brokers.shared.orders import OrderSpec
from core.trading.orders import ENGINE_RESTARTED, Status, client_id, is_final

from ..models.access import Access
from ..models.account import Account
from ..models.orders import Child, Parent, utcnow
from .constants import RATE_LIMIT_BACKOFF, REJECTED, UNREACHABLE
from .ratelimit import PLACE

log = logging.getLogger("volrix.engine")


class SendingMixin:
    async def _send(self, parent: Parent, access: Access) -> None:
        account = self.account(parent.request.account_id, access.broker)
        try:
            try:
                template = await self._prepare(account, access, parent.template)
            except SessionExpired as exc:
                self.credentials.invalidate(account.id)
                parent.stop_reason, parent.stop_error = exc.message, exc.to_error()
                return
            except BrokerError as exc:
                self.route_failed(account, access, exc)
                parent.stop_reason, parent.stop_error = exc.message, exc.to_error()
                return
            parent.template = template
            if "ready" in parent.timing:
                parent.timing["prepared"] = self.clock.now()
            lock = self._leverage_lock(parent, account, access)
            if lock is None:
                await self._send_children(parent, account, access, template)
                return
            async with lock:
                if await self._apply_leverage(parent, account, access, template):
                    await self._send_children(parent, account, access, template)
        except asyncio.CancelledError:
            if not parent.stop_reason:
                parent.stop_reason = "The engine stopped before all of this order was sent."
                parent.stop_error = failure(ENGINE_RESTARTED)
            raise
        finally:
            parent.sending = False
            self._update_parent(parent)
            if parent.queued_modify is not None:
                modify_id, data = parent.queued_modify
                parent.queued_modify = None
                self._spawn(self._modify(parent, modify_id, data), f"modify {modify_id}")
            if self._chased(parent):
                self._spawn(self._chase(parent, account, access), f"chase {parent.intent_id}")

    async def _send_children(
        self, parent: Parent, account: Account, access: Access, template: OrderSpec
    ) -> None:
        if len(parent.planned) == 1:
            await self._send_child(parent, account, access, template, 1, parent.planned[0])
            return
        placing: list[asyncio.Task] = []
        try:
            for seq, quantity in enumerate(parent.planned, start=1):
                if parent.stop_reason or parent.cancel_requested:
                    break
                child = await self._admit_child(parent, account, template, seq, quantity)
                if child is None:
                    break
                placing.append(asyncio.create_task(self._place_child(parent, account, access, child)))
                await asyncio.sleep(0)
            results = await asyncio.gather(*placing, return_exceptions=True)
        except asyncio.CancelledError:
            for task in placing:
                task.cancel()
            await asyncio.gather(*placing, return_exceptions=True)
            raise
        except Exception:
            await asyncio.gather(*placing, return_exceptions=True)
            raise
        for result in results:
            if isinstance(result, BaseException):
                raise result

    async def _send_child(
        self, parent: Parent, account: Account, access: Access, template: OrderSpec, seq: int, quantity: int
    ) -> None:
        child = await self._admit_child(parent, account, template, seq, quantity)
        if child is not None:
            await self._place_child(parent, account, access, child)

    async def _admit_child(
        self, parent: Parent, account: Account, template: OrderSpec, seq: int, quantity: int
    ) -> Child | None:
        cid = client_id(parent.intent_id, seq)
        spec = template.with_(client_id=cid, quantity=quantity * parent.multiplier)
        child = Child(
            client_id=cid,
            seq=seq,
            intent_id=parent.intent_id,
            account_id=account.id,
            quantity=quantity,
            broker_quantity=spec.quantity,
            spec=spec,
            pending_qty=quantity,
        )

        def delayed(wait: float, ahead: int) -> None:
            self.note(
                parent,
                f"Waiting for {self.capabilities[account.broker].name}'s rate limit before sending child {seq} "
                f"(about {wait:.2f} s; {ahead} call(s) ahead).",
                kind="rate_limit",
            )

        waited = await account.limits.acquire(ORDERS, PLACE, delayed)
        if waited > 0:
            log.info("%s child %s waited %.3f s for the rate limit", parent.intent_id, seq, waited)
        if parent.cancel_requested or parent.stop_reason:
            return None
        parent.children.append(child)
        child.placed_at = utcnow()
        return child

    async def _place_child(self, parent: Parent, account: Account, access: Access, child: Child) -> None:
        seq, spec = child.seq, child.spec
        account.used_at = asked = self.clock.now()
        fill = None
        try:
            placement = await self.adapter(account, access).place(access.credentials, access.session, spec)
        except SessionExpired as exc:
            self.credentials.invalidate(account.id)
            child.status, child.reason, child.error = Status.REJECTED, exc.message, exc.to_error()
        except RateLimited as exc:
            log.error(
                "LIMITER BUG: %s answered 429 for a placement (%s); backing off %.0f s, not retrying",
                account.broker,
                exc.message,
                RATE_LIMIT_BACKOFF,
            )
            self._rate_limited(account, "an order placement", exc)
            account.limits.backoff(ORDERS, RATE_LIMIT_BACKOFF)
            child.status = Status.REJECTED
            child.reason = f"The broker's rate limit was hit; not retried. ({exc.message})"
            child.error = exc.to_error()
        except BrokerUnreachable as exc:
            self._unanswered(parent, child, exc.message)
            child.error = exc.to_error()
        except BrokerError as exc:
            self.route_failed(account, access, exc)
            child.status, child.reason, child.error = Status.REJECTED, exc.message, exc.to_error()
        except asyncio.CancelledError:
            self._unanswered(parent, child, "the engine stopped while sending it")
            self._child_changed(parent, child)
            raise
        except Exception as exc:
            log.exception("Placing child %s of %s failed; it may be at the broker", seq, parent.intent_id)
            self._unanswered(parent, child, f"placing it failed: {type(exc).__name__}")
            child.error = failure(UNREACHABLE)
        else:
            self._route_ok(access)
            child.broker_order_id = placement.broker_order_id
            if placement.rejected:
                child.status, child.reason = Status.REJECTED, placement.rejected
                child.error = failure(REJECTED, placement.reply)
            elif placement.row is not None and not account.needs_trade_book:
                fill = self._apply(child, placement.row, parent.multiplier, parent.broker) or None
        if seq == 1:
            self._log_sent(parent, asked, self.clock.now() - asked)
        if is_final(child.status):
            child.pending_qty = 0
        self._child_changed(parent, child, fill)
        if not is_final(child.status):
            self._track(account, child)

    def _unanswered(self, parent: Parent, child: Child, why: str) -> None:
        child.uncertain_since = self.clock.now()
        child.reason = f"No confirmation from the broker yet ({why}); checking its order book."
        parent.stop_reason = f"Stopped sending after child {child.seq} got no answer from the broker."

    def _log_sent(self, parent: Parent, asked: float, answered: float) -> None:
        timing = parent.timing
        if "received" not in timing:
            return
        ready = timing.get("ready", asked)
        prepared = timing.get("prepared", ready)
        log.info(
            "%s: at the engine %.1f ms after it was created; sent %.1f ms after the engine took it "
            "(account access %.1f ms, instrument and checks %.1f ms, broker preparation %.1f ms, "
            "rate limit and leverage %.1f ms); the broker answered in %.1f ms",
            parent.intent_id,
            timing.get("late", 0.0) * 1000,
            (asked - timing["received"]) * 1000,
            timing.get("access", 0.0) * 1000,
            (ready - timing["received"] - timing.get("access", 0.0)) * 1000,
            (prepared - ready) * 1000,
            (asked - prepared) * 1000,
            answered * 1000,
        )

    async def _prepare(self, account: Account, access: Access, spec: OrderSpec) -> OrderSpec:
        category = getattr(account.adapter, "prepare_category", None)
        if category is not None and (name := category(spec)):
            await account.limits.acquire(name)
        return await self.adapter(account, access).prepare(access.credentials, access.session, spec)
