from __future__ import annotations

from typing import Any

from core.messaging.messaging import ORDER_CANCEL, ORDER_INTENT, ORDER_MODIFY
from core.trading import protection

from ..config.manager import CHASE_EVERY_MS, DROP_REASONS
from ..models.account import LegAccount
from ..models.leg import Leg
from ..models.order import LegOrder
from ..models.states import SCHEDULED, STOP
from ..models.values import decimal_text, iso_ms
from . import risk


class OrdersMixin:
    def _delay_ms(self, leg: Leg, kind: str) -> int:
        return int(self._style(leg, kind, None)["delay"] * 1000)

    def _style(self, leg: Leg, kind: str, account: LegAccount | None) -> dict[str, Any]:
        style = leg.styles.get(kind)
        if style is None:
            style = risk.order_style(
                leg.execution.get("entry_order" if kind == "entry" else "exit_order"), kind
            )
            leg.styles[kind] = style
        if kind == "exit" and account is not None and account.market_exit:
            return {**style, "type": "MARKET"}
        return style

    def _send(
        self,
        leg: Leg,
        account: LegAccount,
        kind: str,
        lots: int,
        n: int,
        price: float | None,
        *,
        delay_ms: int = 0,
        attempt: int = 1,
        market: bool = False,
    ) -> LegOrder:
        now = self.clock()
        style = self._style(leg, kind, account)
        order = LegOrder(
            intent_id=f"lg.{leg.uid}.{'e' if kind == 'entry' else 'x'}{n}.{account.account_id}",
            kind=kind,
            side=leg.entry_side if kind == "entry" else leg.exit_side,
            lots=lots,
            order_type="MARKET" if market else style["type"],
            updated_at=iso_ms(now),
            reference_price=price,
            attempt=attempt,
        )
        account.orders.append(order)
        if delay_ms > 0:
            order.status = SCHEDULED
            order.send_at_ms = now + delay_ms
            return order
        self._place(leg, account, order, price)
        return order

    def _place(self, leg: Leg, account: LegAccount, order: LegOrder, price: float | None) -> None:
        now = self.clock()
        if order.kind == "entry" and self._halted(account.account_id) is not None:
            self._drop(order, "CANCELLED", "Not sent: the account was stopped by its limit.", "kill")
            return
        style = self._style(leg, order.kind, account)
        limit = None
        base, _ = self.limit_base(leg.instrument, order.side, style["buffer"], price)
        if order.order_type == "LIMIT" and style["type"] == "LIMIT" and base is not None:
            limit = risk.limit_price(order.side, base, style["buffer"], style["buffer_type"], leg.tick_size)
        else:
            order.order_type = "MARKET"
        order.price = float(limit) if limit is not None else None
        order.reference_price = price
        order.status = "PENDING"
        order.send_at_ms = None
        order.sent_at = iso_ms(now)
        order.updated_at = iso_ms(now)
        after = style["not_filled"]["after"]
        if order.order_type == "LIMIT" and after > 0:
            order.timeout_at_ms = now + int(after * 1000)
        reference = None
        if order.order_type == "MARKET":
            reference = base
            if self._protected(leg):
                percent = self._market_protection(leg)
                order.protection = percent
                order.band = (
                    None
                    if base is None
                    else float(risk.limit_price(order.side, base, percent, "%", leg.tick_size))
                )
                order.timeout_at_ms = now + CHASE_EVERY_MS
        self._dispatch(leg, account, order, limit, reference=reference)

    @staticmethod
    def _protected(leg: Leg) -> bool:
        return protection.required(leg.instrument.split(":")[0])

    @staticmethod
    def _market_protection(leg: Leg) -> float:
        return float(protection.market_percent(leg.option_type))

    def _dispatch(
        self,
        leg: Leg,
        account: LegAccount,
        order: LegOrder,
        limit: Any = None,
        created_at: str | None = None,
        *,
        reference: float | None = None,
    ) -> None:
        payload = {
            "intent_id": order.intent_id,
            "account_id": account.account_id,
            "instrument": leg.instrument,
            "side": order.side,
            "quantity": order.lots,
            "order_type": order.order_type,
            "product": leg.execution.get("product") or "INTRADAY",
            "validity": "DAY",
            "price": None
            if order.price is None
            else (format(limit, "f") if limit is not None else str(order.price)),
            "strategy_id": leg.strategy_id,
            "source": "strategy",
            "created_at": created_at or order.sent_at,
        }
        if order.kind == STOP:
            payload["price"] = decimal_text(order.price)
            payload["trigger_price"] = decimal_text(order.trigger_price)
        if order.order_type == "MARKET":
            payload["price"] = None
            if reference is not None:
                payload["reference_price"] = decimal_text(reference)
        if account.leverage and leg.perpetual:
            payload["leverage"] = account.leverage
        self.outbox.append((ORDER_INTENT.format(account_id=account.account_id), payload, order.intent_id))

    def _send_cancel(self, account: LegAccount, order: LegOrder) -> None:
        order.cancel_sent_ms = self.clock()
        order.cancel_count += 1
        suffix = "" if order.cancel_count == 1 else f":{order.cancel_count}"
        self.outbox.append(
            (
                ORDER_CANCEL.format(account_id=account.account_id),
                {"intent_id": order.intent_id},
                f"{order.intent_id}:cancel{suffix}",
            )
        )

    def _send_modify(
        self,
        account: LegAccount,
        order: LegOrder,
        price: Any,
        *,
        prefix: str = "m",
        order_type: str | None = None,
    ) -> None:
        modify_id = f"{order.intent_id}:{prefix}{order.rounds}"
        payload = {"modify_id": modify_id, "intent_id": order.intent_id, "price": format(price, "f")}
        if order_type:
            payload["order_type"] = order_type
        self.outbox.append((ORDER_MODIFY.format(account_id=account.account_id), payload, modify_id))

    def _send_stop_modify(self, account: LegAccount, order: LegOrder) -> None:
        modify_id = f"{order.intent_id}:t{order.modifies}"
        self.outbox.append(
            (
                ORDER_MODIFY.format(account_id=account.account_id),
                {
                    "modify_id": modify_id,
                    "intent_id": order.intent_id,
                    "price": decimal_text(order.want_price),
                    "trigger_price": decimal_text(order.want_trigger),
                },
                modify_id,
            )
        )

    def _drop(self, order: LegOrder, status: str, reason: str, cancel: str | None) -> None:
        order.status = status
        order.final = True
        order.reason = reason
        order.cancel = cancel
        order.send_at_ms = None
        order.timeout_at_ms = None
        order.updated_at = iso_ms(self.clock())

    def _cancel(self, leg: Leg, account: LegAccount, order: LegOrder, why: str) -> None:
        if order.final or order.cancel:
            return
        if order.scheduled:
            self._drop(order, "CANCELLED", f"Not sent: {DROP_REASONS.get(why, why)}.", why)
            return
        order.cancel = why
        if order.kind == STOP:
            order.cancel_at_ms = order.cancel_at_ms or self.clock()
        self._send_cancel(account, order)
