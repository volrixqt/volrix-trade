from __future__ import annotations

import logging
from dataclasses import replace
from decimal import Decimal

from brokers.shared.base import BrokerError
from brokers.shared.capabilities import QUOTES
from brokers.shared.orders import OrderSpec
from core.trading import protection

from ..models.access import Access
from ..models.account import Account
from ..models.orders import Parent

log = logging.getLogger("volrix.engine")


class ChaseMixin:
    def _chased(self, parent: Parent) -> bool:
        return (
            parent.request.source == "manual"
            and parent.request.order_type == "MARKET"
            and not parent.request.after_market
            and protection.required(parent.segment)
            and parent.template is not None
            and not parent.final
            and any(c.broker_order_id for c in parent.children)
        )

    async def _reference(self, parent: Parent, account: Account, access: Access) -> Decimal | None:
        request = parent.request
        if self.touch is not None:
            try:
                found = await self.touch(request.instrument, request.side)
            except Exception as exc:
                log.warning("%s: no live price for the chase (%s)", parent.intent_id, type(exc).__name__)
                found = None
            if found is not None:
                return found
        quote = getattr(self.adapter(account, access), "last_price", None)
        if quote is None or parent.template is None:
            return None
        await account.limits.acquire(QUOTES)
        try:
            return await quote(access.credentials, access.session, parent.template)
        except BrokerError as exc:
            log.warning("%s: no broker quote for the chase (%s)", parent.intent_id, exc.message)
            return None

    @staticmethod
    def _working(side: str, template: OrderSpec, percent: Decimal) -> Decimal | None:
        if template.order_type == "LIMIT" and template.price is not None:
            return template.price
        if template.reference_price is not None:
            return protection.band_price(side, template.reference_price, percent, template.tick_size)
        return None

    async def _chase(self, parent: Parent, account: Account, access: Access) -> None:
        side = parent.request.side
        percent = protection.market_percent(parent.template.instrument_type if parent.template else None)
        for round_ in range(1, protection.CHASE_ROUNDS + 1):
            await self.clock.sleep(self.chase_every)
            if parent.final or parent.cancel_requested or parent.template is None:
                return
            if parent.sending:
                continue
            reference = await self._reference(parent, account, access)
            if reference is None or parent.final or parent.cancel_requested:
                continue
            template = parent.template
            working = self._working(side, template, percent)
            seen = reference
            if working is not None and (reference > working if side == "BUY" else reference < working):
                reference = working
                log.warning(
                    "%s: the live price %s is past the working limit %s; re-pricing from the limit",
                    parent.intent_id,
                    seen,
                    working,
                )
            price = protection.band_price(side, reference, percent, template.tick_size)
            if template.order_type == "LIMIT" and template.price == price:
                continue
            request = replace(parent.request, order_type="LIMIT", price=price, trigger_price=None)
            template = template.with_(order_type="LIMIT", price=price, trigger_price=None, protection=percent)
            if parent.applied is None:
                parent.applied = (parent.request, parent.template)
            parent.request, parent.template = request, template
            self._update_parent(parent, force=True)
            self.note(
                parent,
                f"Not filled yet: moving the protected market order to LIMIT {price}, {percent}% past "
                f"{reference} (chase {round_} of {protection.CHASE_ROUNDS})."
                + (
                    ""
                    if seen == reference
                    else f" The live price {seen} is past the working limit, so this re-price moves one "
                    "band from the limit."
                ),
                kind="chase",
            )
            await self._modify_children(
                parent, account, access, template, f"{parent.intent_id}:c{round_}", request, wait=0.0
            )
        if parent.final or parent.cancel_requested:
            return
        last = parent.template.price if parent.template else None
        name = parent.instrument_name or parent.request.instrument
        message = (
            f"The protected market order {parent.intent_id} ({side} {name}) isn't filled after "
            f"{protection.CHASE_ROUNDS} re-prices; it stays working at LIMIT {last}. Nothing more is done "
            "automatically: change or cancel it from Orders."
        )
        self.note(parent, message, kind="chase", status="STUCK", ref=f"chase:{parent.intent_id}")
        self._alert(
            parent.request.account_id,
            "critical",
            "chase",
            f"Order {parent.intent_id} not filled",
            message,
            key=f"engine:chase:{parent.intent_id}",
            category="orders",
        )
