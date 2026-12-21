from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from brokers.kite.orders import MAX_MODIFICATIONS as KITE_MAX_MODIFICATIONS
from brokers.shared.base import BrokerError, RateLimited, SessionExpired
from brokers.shared.capabilities import ORDERS
from brokers.shared.orders import BrokerOrder, NotAtExchange, OrderSpec
from core.trading.orders import PRICE_SYMBOL, OrderInvalid, OrderRequest, is_final, plan

from ..models.access import Access, AccountUnavailable
from ..models.account import Account
from ..models.orders import Child, Parent, money, utcnow
from .constants import (
    MODIFIABLE_TYPES,
    MODIFY_ATTEMPTS,
    MODIFY_CONFIRM_TIMEOUT,
    MODIFY_WAIT,
    RATE_LIMIT_BACKOFF,
)
from .ratelimit import PLACE

log = logging.getLogger("volrix.engine")


class ModifiesMixin:
    def _confirm_modify(self, parent: Parent, child: Child, row: BrokerOrder, now: float) -> None:
        if child.expect is None:
            return
        modify_id, price, trigger, deadline = child.expect
        ref = f"modconfirm:{modify_id}:{child.client_id}"
        symbol = PRICE_SYMBOL.get(child.spec.segment, "₹")
        if (price is None or row.price == price) and (trigger is None or row.trigger_price == trigger):
            child.expect = None
            self._child_changed(parent, child)
            shown = ", ".join(
                part
                for part in (
                    f"price {symbol}{money(row.price)}" if price is not None else "",
                    f"trigger {symbol}{money(row.trigger_price)}" if trigger is not None else "",
                )
                if part
            )
            self.note(
                parent,
                f"Modify {modify_id}: the order book shows child {child.seq} at {shown or 'the new type'}.",
                kind="modify",
                child=child,
                status="CONFIRMED",
                ref=ref,
            )
        elif is_final(row.status) or now > deadline:
            child.expect = None
            self.note(
                parent,
                f"Modify {modify_id}: child {child.seq} doesn't show the change in the order book "
                f"(price {symbol}{money(row.price)}, trigger {symbol}{money(row.trigger_price)}, "
                f"{row.broker_status or row.status}).",
                kind="modify",
                child=child,
                status="NOT_CONFIRMED",
                ref=ref,
            )

    async def modify(self, data: dict[str, Any], signed_at: float | None = None) -> bool:
        modify_id = str(data.get("modify_id") or "").strip()[:64]
        intent_id = str(data.get("intent_id") or "")
        if not modify_id:
            log.error("Dropped a modify without a modify_id for %s", intent_id)
            return False
        if modify_id in self.known_modifies:
            log.warning("Ignored duplicate modify %s", modify_id)
            return False
        self.known_modifies.add(modify_id)
        parent = self.parents.get(intent_id)
        age = None if signed_at is None else utcnow().timestamp() - signed_at
        if age is not None and self.modify_ttl and abs(age) > self.modify_ttl:
            log.warning("Refused modify %s of %s: signed %d s ago", modify_id, intent_id[:64], int(age))
            when = f"{int(age)} s after it was sent" if age > 0 else f"dated {int(-age)} s ahead of its clock"
            if parent is not None:
                self.note(
                    parent,
                    f"Modify {modify_id} rejected: it reached the engine {when}, so it wasn't applied. "
                    "Send the change again if it is still wanted.",
                    kind="modify",
                    status="REJECTED",
                    ref=f"mod:{modify_id}",
                )
            return False
        if parent is None and intent_id in self.admitting:
            self.admitting[intent_id]["modify"] = (modify_id, data)
            return True
        if parent is None:
            log.warning("Modify %s: unknown order %s", modify_id, intent_id)
            return False
        if parent.sending and not parent.final and not parent.cancel_requested:
            return self._queue_modify(parent, modify_id, data)
        return await self._modify(parent, modify_id, data)

    def _queue_modify(self, parent: Parent, modify_id: str, data: dict[str, Any]) -> bool:
        if parent.queued_modify is not None:
            earlier = parent.queued_modify[0]
            self.note(
                parent,
                f"Modify {earlier} skipped: {modify_id} replaced it before the children were placed.",
                kind="modify",
                status="SKIPPED",
                ref=f"mod:{earlier}",
            )
        parent.queued_modify = (modify_id, data)
        self.note(
            parent,
            f"Modify {modify_id} queued: children are still being sent; it goes out once they are placed.",
            kind="modify",
            status="QUEUED",
            ref=f"modq:{modify_id}",
        )
        return True

    async def _modify(self, parent: Parent, modify_id: str, data: dict[str, Any]) -> bool:
        def refuse(reason: str) -> bool:
            self.note(
                parent,
                f"Modify {modify_id} rejected: {reason}",
                kind="modify",
                status="REJECTED",
                ref=f"mod:{modify_id}",
            )
            return False

        if data.get("quantity") not in (None, ""):
            return refuse("Quantity can't be modified; cancel and place a new order.")
        if parent.final:
            return refuse("the order is already final.")
        if parent.cancel_requested:
            return refuse("the order is being cancelled.")
        if parent.template is None or parent.broker is None:
            return refuse("the order can't be modified.")
        changes = {key: data[key] for key in ("order_type", "price", "trigger_price") if key in data}
        if not changes:
            return refuse("nothing to change.")
        merged = {**parent.request.to_dict(), **changes, "created_at": None}
        if merged["order_type"] in ("SL_M", "MARKET") and "price" not in changes:
            merged["price"] = None
        if merged["order_type"] in ("LIMIT", "MARKET") and "trigger_price" not in changes:
            merged["trigger_price"] = None
        try:
            request = OrderRequest.from_dict(merged)
        except OrderInvalid as exc:
            return refuse(exc.message)
        if request.order_type not in MODIFIABLE_TYPES or parent.request.order_type not in MODIFIABLE_TYPES + (
            "MARKET",
        ):
            return refuse("orders can be changed between LIMIT, SL and SL-M only.")
        master = self.master()
        instrument = await master.fetch(request.instrument, parent.broker) if master else None
        try:
            plan(replace(request, max_child_qty=None), instrument, parent.broker, today=self.today())
        except OrderInvalid as exc:
            return refuse(exc.message)
        try:
            access = await self.credentials.get(request.account_id)
        except AccountUnavailable as exc:
            return refuse(str(exc))
        account = self.account(request.account_id, access.broker)
        template = parent.template.with_(
            order_type=request.order_type, price=request.price, trigger_price=request.trigger_price
        )
        try:
            template = await self._prepare(account, access, template)
        except BrokerError as exc:
            self.route_failed(account, access, exc)
            return refuse(exc.message)
        if parent.final:
            return refuse("the order is already final.")
        if parent.cancel_requested:
            return refuse("the order is being cancelled.")
        if parent.applied is None:
            parent.applied = (parent.request, parent.template)
        parent.request = request
        parent.template = template
        self._update_parent(parent, force=True)
        self.note(
            parent,
            f"Modify {modify_id} requested: {', '.join(f'{k} {v}' for k, v in changes.items())}.",
            kind="modify",
            status="REQUESTED",
            ref=f"modreq:{modify_id}",
        )
        self._spawn(
            self._modify_children(parent, account, access, template, modify_id, request),
            f"modify {modify_id}",
        )
        return True

    async def _modify_children(
        self,
        parent: Parent,
        account: Account,
        access: Access,
        template: OrderSpec,
        modify_id: str,
        request: OrderRequest | None = None,
        wait: float = MODIFY_WAIT,
    ) -> None:
        results: dict[str, int] = {"MODIFIED": 0, "REJECTED": 0, "SKIPPED": 0}
        name = self.capabilities[account.broker].name
        deadline = self.clock.now() + wait
        while self.clock.now() < deadline and any(
            c.broker_order_id is None and not is_final(c.status) for c in parent.children
        ):
            await self.clock.sleep(0.25)
        async def one(child: Child) -> None:
            def result(outcome: str, message: str) -> None:
                results[outcome] += 1
                self.note(
                    parent,
                    f"Modify {modify_id}: child {child.seq} {outcome.lower()}{': ' + message if message else ''}",
                    kind="modify",
                    child=child,
                    status=outcome,
                    ref=f"mod:{modify_id}:{child.client_id}",
                )

            if is_final(child.status):
                result("SKIPPED", f"already {child.status.lower()}.")
                return
            if parent.cancel_requested:
                result("SKIPPED", "the order is being cancelled.")
                return
            if child.broker_order_id is None:
                result("REJECTED", "the broker hasn't confirmed this child yet.")
                return
            if account.broker == "kite" and child.modifications >= KITE_MAX_MODIFICATIONS:
                result("REJECTED", f"Kite allows {KITE_MAX_MODIFICATIONS} modifications per order.")
                return
            spec = template.with_(client_id=child.client_id, quantity=child.broker_quantity)

            def delayed(wait: float, ahead: int) -> None:
                self.note(
                    parent,
                    f"Waiting for {name}'s rate limit before modifying child {child.seq} "
                    f"(about {wait:.2f} s; {ahead} call(s) ahead).",
                    kind="rate_limit",
                )

            try:
                if not await self._send_modify(account, access, parent, child, spec, delayed):
                    result("SKIPPED", "the order is being cancelled.")
                    return
            except RateLimited as exc:
                log.error("LIMITER BUG: %s answered 429 to a modify (%s)", account.broker, exc.message)
                self._rate_limited(account, "a modify", exc)
                account.limits.backoff(ORDERS, RATE_LIMIT_BACKOFF)
                result("REJECTED", f"the broker's rate limit was hit; not retried. ({exc.message})")
                return
            except SessionExpired as exc:
                self.credentials.invalidate(account.id)
                result("REJECTED", exc.message)
                return
            except BrokerError as exc:
                self.route_failed(account, access, exc)
                result("REJECTED", exc.message)
                return
            child.modifications += 1
            child.spec = spec
            child.expect = (
                modify_id,
                spec.price,
                spec.trigger_price,
                self.clock.now() + MODIFY_CONFIRM_TIMEOUT,
            )
            result("MODIFIED", "sent; waiting for the order book to show it.")
            self._track(account, child)

        children = list(parent.children)
        if len(children) == 1:
            await one(children[0])
        else:
            outcomes = await asyncio.gather(*(one(child) for child in children), return_exceptions=True)
            for outcome in outcomes:
                if isinstance(outcome, BaseException):
                    raise outcome
        if results["MODIFIED"]:
            if request is not None:
                parent.applied = (request, template)
        elif parent.applied is not None and parent.template is template:
            parent.request, parent.template = parent.applied
            self._update_parent(parent, force=True)
        if results["MODIFIED"] and not results["REJECTED"]:
            overall = "MODIFIED"
        elif results["MODIFIED"]:
            overall = "PARTIAL"
        else:
            overall = "REJECTED" if results["REJECTED"] else "SKIPPED"
        self.note(
            parent,
            f"Modify {modify_id}: {overall.lower()} ({results['MODIFIED']} modified, "
            f"{results['REJECTED']} rejected, {results['SKIPPED']} skipped).",
            kind="modify",
            status=overall,
            ref=f"mod:{modify_id}",
        )

    async def _send_modify(
        self,
        account: Account,
        access: Access,
        parent: Parent,
        child: Child,
        spec: OrderSpec,
        delayed: Callable[[float, int], None],
    ) -> bool:
        for attempt in range(1, MODIFY_ATTEMPTS + 1):
            await account.limits.acquire(ORDERS, PLACE, delayed)
            if parent.cancel_requested:
                return False
            try:
                await self.adapter(account, access).modify(
                    access.credentials, access.session, spec, child.broker_order_id, child.exchange_order_id
                )
                return True
            except NotAtExchange:
                if attempt >= MODIFY_ATTEMPTS or is_final(child.status):
                    raise
                await self.clock.sleep(1.0)
