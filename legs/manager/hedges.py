from __future__ import annotations

from typing import Any

from ..config.manager import HEDGE_ENDED, HEDGE_NOT_FILLED, HEDGE_WAIT_MS
from ..models.account import LegAccount
from ..models.leg import Leg
from ..models.order import LegOrder
from ..models.states import DONE
from ..models.values import plural


class HedgesMixin:
    @staticmethod
    def _entering_side(data: Any) -> str | None:
        if not isinstance(data, dict):
            return None
        wait = data.get("wait")
        if isinstance(wait, dict) and wait.get("isWT"):
            return None
        return str(data.get("side") or "").strip().lower()

    def _unhedged_sell(self, data: Any) -> bool:
        if self._entering_side(data) != "sell":
            return False
        execution = data.get("execution")
        return not (isinstance(execution, dict) and execution.get("hedge_not_filled") == "send")

    @classmethod
    def _hedge_first(cls, request: dict[str, Any], items: list[Any]) -> bool:
        legs = [data for data in items if isinstance(data, dict)]
        asked = request.get("hedge_first") is True or any(
            isinstance(data.get("execution"), dict) and data["execution"].get("hedge_first") is True
            for data in legs
        )
        if not asked:
            return False
        sides = {cls._entering_side(data) for data in legs}
        return "buy" in sides and "sell" in sides

    @staticmethod
    def _hedge_order(items: list[Any]) -> list[int]:
        def buy(index: int) -> bool:
            data = items[index]
            return isinstance(data, dict) and str(data.get("side") or "").strip().lower() == "buy"

        indices = range(len(items))
        return [i for i in indices if buy(i)] + [i for i in indices if not buy(i)]

    def _hedge_state(self, buys: tuple[str, ...], account_id: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
        waiting: list[str] = []
        failed: list[str] = []
        for uid in buys:
            leg = self.legs.get(uid)
            if leg is None:
                continue
            for account in leg.accounts:
                if account.account_id != account_id:
                    continue
                if account.entered >= account.lots:
                    if leg.state == DONE or account.held < account.lots:
                        failed.append(uid)
                    continue
                if any(not order.final for order in account.entries()):
                    waiting.append(uid)
                else:
                    failed.append(uid)
        return tuple(waiting), tuple(failed)

    def _hedge_pending(self, buys: tuple[str, ...], account_id: int) -> tuple[str, ...]:
        return self._hedge_state(buys, account_id)[0]

    @staticmethod
    def _hedge_naked(leg: Leg) -> bool:
        return leg.execution.get("hedge_not_filled") == "send"

    def _hedge_delay(self, leg: Leg, account_id: int, hedge: tuple[str, ...], delay_ms: int) -> int:
        if not hedge or leg.side != "sell":
            return delay_ms
        return delay_ms + HEDGE_WAIT_MS if self._hedge_pending(hedge, account_id) else delay_ms

    def _hold_for_hedge(
        self, leg: Leg, account: LegAccount, order: LegOrder, buys: tuple[str, ...], earliest: int
    ) -> None:
        self.hedge_waits[order.intent_id] = (leg.uid, account.account_id, buys, earliest)
        order.hedge = buys
        order.hedge_after_ms = earliest

    def _release_hedged(self, buy_uid: str) -> None:
        now = self.clock()
        for intent_id, (uid, account_id, buys, earliest) in list(self.hedge_waits.items()):
            leg = self.legs.get(uid)
            found = leg.order(intent_id) if leg is not None else None
            if found is None or not found[1].scheduled:
                self.hedge_waits.pop(intent_id, None)
                continue
            if buy_uid not in buys:
                continue
            waiting, failed = self._hedge_state(buys, account_id)
            account, order = found
            if failed and not self._hedge_naked(leg):
                self._hedge_unfilled(leg, account, order, failed, HEDGE_ENDED)
                continue
            if waiting:
                continue
            order.send_at_ms = max(now, earliest)
            if order.send_at_ms <= now:
                self._fire(leg, account, order, now)

    def _hedge_blocks(self, leg: Leg, account: LegAccount, order: LegOrder) -> bool:
        held = self.hedge_waits.get(order.intent_id)
        if held is None or self._hedge_naked(leg):
            return False
        waiting, failed = self._hedge_state(held[2], account.account_id)
        if failed:
            self._hedge_unfilled(leg, account, order, failed, HEDGE_ENDED)
            return True
        if waiting:
            self._hedge_unfilled(leg, account, order, waiting, "still not filled when the wait ended")
            return True
        return False

    def _hedge_unfilled(
        self, leg: Leg, account: LegAccount, order: LegOrder, buys: tuple[str, ...], why: str
    ) -> None:
        self.hedge_waits.pop(order.intent_id, None)
        before = (account.entered, account.exited, leg.phase, leg.final)
        self._drop(order, "CANCELLED", HEDGE_NOT_FILLED, "hedge")
        who = self._who(account)
        names = ", ".join(self.legs[uid].label for uid in buys if uid in self.legs) or "the BUY legs"
        account.error = HEDGE_NOT_FILLED
        self._alert(
            leg,
            "critical",
            f"hedge:{account.account_id}",
            f"{leg.strategy_name or 'Strategy'}: {leg.label} not sold in {who}, its hedge didn't fill",
            f"{who}: the entry to sell {plural(order.lots, leg.unit)} of {leg.label} was held for its hedge "
            f"({names}), which was {why}, so it was dropped rather than sent as a naked short. Check the "
            "account: the BUY legs that did fill are still held.",
            account.account_id,
        )
        self._order_changed(leg, account, order, *before)
