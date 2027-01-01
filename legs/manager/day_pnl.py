from __future__ import annotations

import logging
from datetime import datetime, time
from typing import Any

from core.scheduling.market_calendar import IST

from ..config.manager import CLOSE_WAIT_MS
from ..models.account import LegAccount
from ..models.errors import LegError
from ..models.leg import Leg
from ..models.limit import CLOSES_UID, TODAY, AccountLimit
from ..models.states import EXIT_SIDE
from ..models.values import as_float, ms_of

log = logging.getLogger("volrix.legs")


class DayPnlMixin:
    """Today's share of a position's P&L: one held since an earlier day counts from the previous close.

    Each day starts with the closes the leg handler saw itself. The backend sends the ones it missed, and if no
    close arrives in time the position counts from its first price today, marked as an estimate.
    """

    def _day_start(self, now: int) -> int:
        return int(datetime.combine(self._ist_day(now), time.min, IST).timestamp() * 1000)

    def restore_closes(self, data: dict[str, Any]) -> None:
        found = data.get("prices")
        if data.get("day") != self._today(self.clock()) or not isinstance(found, dict):
            return
        self.closes_day = data["day"]
        for key, item in found.items():
            price = as_float(item[0]) if isinstance(item, list) and len(item) == 2 else None
            if price is not None and price > 0:
                self.day_closes[str(key)] = (price, bool(item[1]))

    def _save_closes(self) -> None:
        if self.on_limit is not None:
            prices = {key: list(item) for key, item in self.day_closes.items()}
            self.on_limit({"uid": CLOSES_UID, "day": self.closes_day, "prices": prices})

    def _roll_closes(self, now: int) -> None:
        day = self._today(now)
        if self.closes_day == day:
            return
        self.closes_day = day
        self.day_closes = {}
        self.close_waits = {}
        start = self._day_start(now)
        for leg in self.legs.values():
            found = self.open_marks.get(leg.instrument) or self.prices.get(leg.instrument)
            if found is not None and 0 < found[1] < start and any(a.held for a in leg.accounts):
                _, first, _ = self.mark_firsts.get(leg.instrument, (None, found[1], 0))
                self.day_closes[leg.instrument] = (found[0], first != found[1])
        self._save_closes()

    def _previous_close(self, key: str, now: int, spare: float | None = None) -> float | None:
        found = self.day_closes.get(key)
        if found is not None:
            return found[0]
        since, price = self.close_waits.get(key, (now, None))
        if price is None:
            kept = self.open_marks.get(key)
            # A price saved with a leg can be hours old, so it never stands in for the close.
            price = kept[0] if kept is not None and kept[1] else self.last(key) or self.marks.get(key)
            price = spare if price is None else price
            self.close_waits[key] = (since, price)
        if price is None or now - since < CLOSE_WAIT_MS:
            return None
        log.warning("No previous close for %s; counting today's move from %s", key, price)
        self.day_closes[key] = (price, False)
        self._save_closes()
        return price

    def _settle_close(self, key: str) -> None:
        """Takes the first price known today as the close now, because the leg that needs it is being forgotten."""
        price = self.close_waits.get(key, (0, None))[1]
        if price is not None and key not in self.day_closes:
            self.day_closes[key] = (price, False)
            self._save_closes()

    @staticmethod
    def _flat_price(leg: Leg, account: LegAccount) -> float | None:
        prices = (account.flat_price, account.flat_mark, account.exit_avg, leg.exit_price)
        return next((price for price in prices if price is not None), None)

    def _filled_today(self, at: str | None, fallback: int | None, day: str) -> bool:
        filled = ms_of(at) or fallback
        return bool(filled) and self._today(filled) == day

    def _fills(
        self, leg: Leg, account: LegAccount, day: str
    ) -> tuple[int, list[tuple[int, float]], list[tuple[int, float]]]:
        """Lots held when the day began, then today's entries and today's exits as (lots, price)."""
        opening = 0
        bought: list[tuple[int, float]] = []
        sold: list[tuple[int, float]] = []
        for order in account.orders:
            if not order.filled:
                continue
            leaving = order.kind in EXIT_SIDE
            if not self._filled_today(order.updated_at, ms_of(order.sent_at), day):
                opening += -order.filled if leaving else order.filled
                continue
            spare = (account.exit_avg, leg.exit_price) if leaving else (account.entry_avg, leg.entry_price)
            price = next((p for p in (order.average_price, *spare) if p is not None), None)
            if price is not None:
                (sold if leaving else bought).append((order.filled, price))
        if account.flat:
            if self._filled_today(account.flat_at, ms_of(leg.exit_at) or leg.updated_ms, day):
                price = self._flat_price(leg, account)
                if price is not None:
                    sold.append((account.flat, price))
            else:
                opening -= account.flat
        return max(opening, 0), bought, sold

    def _day_start_price(self, leg: Leg, account: LegAccount, now: int) -> float | None:
        """What today's P&L counts the account's lots from: the previous close, averaged with today's entries."""
        opening, bought, sold = self._fills(leg, account, self._today(now))
        lots_in = opening + sum(lots for lots, _ in bought)
        if not lots_in:
            return None
        cost = sum(lots * price for lots, price in bought)
        if opening:
            spare = sold[0][1] if sold and not account.held else None
            close = self._previous_close(leg.instrument, now, spare)
            if close is None:
                return None
            cost += opening * close
        return cost / lots_in

    def _leg_account_day_pnl(self, leg: Leg, account: LegAccount, now: int) -> float | None:
        opening, bought, sold = self._fills(leg, account, self._today(now))
        if not opening and not bought:
            return 0.0
        if opening and not account.held and not sold:
            return 0.0
        start = self._day_start_price(leg, account, now)
        if start is None:
            return None
        total = sum(lots * (price - start) for lots, price in sold)
        if account.held:
            price = self._mark(leg.instrument)
            if price is None:
                return None
            total += account.held * (price - start)
        return total * leg.lot_size * leg.sign

    def _carried(self, now: int, account_id: int | None = None) -> dict[str, Leg]:
        day = self._today(now)
        return {
            leg.instrument: leg
            for leg in self.legs.values()
            for account in leg.accounts
            if account_id in (None, account.account_id) and self._fills(leg, account, day)[0]
        }

    def _closes_wanted(self, now: int) -> list[str]:
        return [key for key in self._carried(now) if not self.day_closes.get(key, (0, False))[1]]

    def _estimated(self, now: int, account_id: int) -> list[str]:
        return sorted(
            leg.display or leg.symbol or key
            for key, leg in self._carried(now, account_id).items()
            if key in self.day_closes and not self.day_closes[key][1]
        )

    def _reset_pnl(self, limit: AccountLimit, now: int) -> float:
        """Today's P&L of the positions a new day started without, so a corrected close doesn't bring it back."""
        if limit.offset_day != self._today(now):
            return 0.0
        total = 0.0
        for uid in limit.reset_uids:
            leg = self.legs.get(uid)
            account = leg.account(limit.account_id) if leg is not None else None
            if account is not None and self._counts_today(leg, account, limit.offset_day):
                total += (self._leg_account_day_pnl(leg, account, now) or 0.0) * limit.factor(leg.currency)
        return total

    def _before_today(self, leg: Leg, account: LegAccount, now: int) -> dict[str, float | None] | None:
        """How much of the account's P&L from entry was made before today, and what today's counts from. None if
        nothing filled before today. The amount doesn't depend on the current price, so any price gives it."""
        day = self._today(now)
        if all(self._filled_today(o.updated_at, ms_of(o.sent_at), day) for o in account.orders if o.filled):
            return None
        start = self._day_start_price(leg, account, now)
        self.mark_over = {leg.instrument: start or account.entry_avg or leg.entry_price or 0.0}
        try:
            entry, today = self._leg_account_pnl(leg, account), self._leg_account_day_pnl(leg, account, now)
        finally:
            self.mark_over = {}
        return {"start": start, "before": None if entry is None or today is None else round(entry - today, 8)}

    def _op_day_starts(self, request: dict[str, Any]) -> dict[str, Any]:
        now = self.clock()
        self._roll_closes(now)
        self._note_marks(now)
        found: dict[str, dict[str, Any]] = {}
        for leg in self.legs.values():
            for account in leg.accounts:
                if account.entered and (item := self._before_today(leg, account, now)) is not None:
                    found.setdefault(leg.uid, {})[str(account.account_id)] = item
        return {"ok": True, "day": self._today(now), "legs": found}

    def _op_limits_closes(self, request: dict[str, Any]) -> dict[str, Any]:
        closes = request.get("closes")
        if not isinstance(closes, dict):
            raise LegError("Give the previous closes.")
        now = self.clock()
        self._roll_closes(now)
        if request.get("day") != self.closes_day:
            raise LegError("These closes are for another day.")
        wanted = set(self._closes_wanted(now))
        before = {limit.account_id: self._reset_pnl(limit, now) for limit in self.limits.values()}
        taken = 0
        for key, value in closes.items():
            price = as_float(value)
            if key in wanted and price is not None and 0 < price < float("inf"):
                self.day_closes[key] = (price, True)
                taken += 1
        if taken:
            self._save_closes()
            for limit in self.limits.values():
                change = self._reset_pnl(limit, now) - before[limit.account_id]
                self._add_offsets(limit, self.closes_day, {TODAY: -change})
        return {"ok": True, "taken": taken}
