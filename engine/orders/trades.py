from __future__ import annotations

import logging

from brokers.shared.capabilities import TRADE_BOOK
from brokers.shared.orders import BrokerOrder, BrokerTrade
from core.trading.orders import Status, is_final

from ..models.account import Account
from ..models.orders import iso, money, utcnow
from .constants import FAST_WINDOW_MAX, TRADE_ATTEMPTS

log = logging.getLogger("volrix.engine")


class TradesMixin:
    def _trades_due_in(self, account: Account) -> float | None:
        if account.needs_trade_book or not hasattr(account.adapter, "trade_book"):
            return None
        limiter = account.limits[TRADE_BOOK]
        now = self.clock.now()
        pace = limiter.pace(now, FAST_WINDOW_MAX, since=limiter.last)
        due = limiter.wait_time(now)
        if account.trades_read_at is not None:
            due = max(due, account.trades_read_at + max(self.poll_interval, pace.gap) - now)
        return max(due, 0.0)

    async def _trade_book_fills(self, account: Account) -> None:
        account.trades_read_at = self.clock.now()
        if not await account.limits.acquire_read(TRADE_BOOK, within=0.0):
            return
        trades = await self._call(account, "trade_book", TRADE_BOOK)
        if trades is not None:
            self.fills_from_trades(account, trades)

    def fills_from_trades(self, account: Account, trades: list[BrokerTrade]) -> None:
        now = self.clock.now()
        for child in list(account.tracked.values()):
            parent = self.parents.get(child.intent_id)
            if parent is None or (not child.broker_order_id and not child.exchange_order_id):
                continue
            mine = [
                t
                for t in trades
                if (child.broker_order_id and t.broker_order_id == child.broker_order_id)
                or (child.exchange_order_id and t.exchange_order_id == child.exchange_order_id)
            ]
            if not mine:
                continue
            m = max(parent.multiplier, 1)
            fills = {t.trade_id: t for t in mine if t.quantity > 0}
            if not fills:
                continue
            top = max(fills.values(), key=lambda t: t.quantity)
            filled = sum(t.quantity for t in fills.values())
            price = sum(t.price * t.quantity for t in fills.values()) / filled
            if filled > child.broker_quantity:
                filled, price = top.quantity, top.price
            filled = min(filled, child.broker_quantity)
            if filled // m <= child.filled_qty:
                continue
            done = filled >= child.broker_quantity
            row = BrokerOrder(
                broker_order_id=child.broker_order_id or top.broker_order_id or "",
                client_id=None,
                status=Status.EXECUTED if done else Status.PENDING,
                quantity=child.broker_quantity,
                filled_qty=filled,
                pending_qty=child.broker_quantity - filled,
                cancelled_qty=0,
                average_price=price,
                exchange_order_id=top.exchange_order_id or child.exchange_order_id,
                placed_at=None,
                exchange_at=top.at,
                message=None,
                broker_status="EXECUTED (trade book)" if done else child.broker_status,
            )
            log.info(
                "Account %s: the trade book shows %d of %d executed for %s (order %s) while the order book "
                "is rate-limited",
                account.id,
                filled,
                child.broker_quantity,
                child.intent_id,
                child.broker_order_id,
            )
            fill = self._apply(child, row, parent.multiplier, parent.broker)
            if fill is not False:
                child.seen_at = now
                self._child_changed(parent, child, fill or None)
            if is_final(child.status):
                account.tracked.pop(child.client_id, None)

    def record_trades(self, account: Account, trades: list[BrokerTrade] | None) -> None:
        by_order: dict[str, list[BrokerTrade]] = {}
        by_exchange: dict[str, list[BrokerTrade]] = {}
        for trade in trades or []:
            if trade.broker_order_id:
                by_order.setdefault(trade.broker_order_id, []).append(trade)
            elif trade.exchange_order_id:
                by_exchange.setdefault(trade.exchange_order_id, []).append(trade)
        for child in list(account.trades_due.values()):
            parent = self.parents.get(child.intent_id)
            if parent is None:
                account.trades_due.pop(child.client_id, None)
                continue
            m = max(parent.multiplier, 1)
            mine = by_order.get(child.broker_order_id or "", []) + by_exchange.get(
                child.exchange_order_id or "", []
            )
            for trade in mine:
                if trade.trade_id in child.trades or trade.quantity <= 0:
                    continue
                child.trades[trade.trade_id] = trade.quantity
                self.publish(
                    child.account_id,
                    {
                        "type": "trade",
                        "trade": {
                            "intent_id": child.intent_id,
                            "client_id": child.client_id,
                            "account_id": child.account_id,
                            "trade_id": trade.trade_id,
                            "broker_order_id": trade.broker_order_id or child.broker_order_id,
                            "exchange_order_id": trade.exchange_order_id or child.exchange_order_id,
                            "quantity": trade.quantity // m,
                            "broker_quantity": trade.quantity,
                            "price": money(trade.price),
                            "at": iso(trade.at or utcnow()),
                        },
                    },
                    f"t:{child.client_id}:{trade.trade_id}"[:120],
                )
            child.trade_checks += 1
            traced = sum(child.trades.values())
            if traced >= child.filled_qty * m:
                account.trades_due.pop(child.client_id, None)
            elif child.trade_checks >= TRADE_ATTEMPTS:
                account.trades_due.pop(child.client_id, None)
                log.warning(
                    "%s child %s: trade book shows %d of %d executed after %d reads; giving up",
                    child.intent_id,
                    child.client_id,
                    traced,
                    child.filled_qty * m,
                    child.trade_checks,
                )
