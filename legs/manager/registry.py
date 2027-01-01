from __future__ import annotations

from typing import Any

from ..config.manager import FORGET_AFTER_MS
from ..models.errors import LegError
from ..models.leg import Leg
from ..models.states import AP, DONE, WT
from ..models.values import ms_of
from . import risk


class RegistryMixin:
    def forget(self, now: int) -> int:
        dropped = 0
        for leg in list(self.legs.values()):
            if leg.final and leg.updated_ms and now - leg.updated_ms > FORGET_AFTER_MS:
                self._forget_leg(leg)
                dropped += 1
        return dropped

    def _forget_leg(self, leg: Leg) -> None:
        if self.limits:
            self._keep_pnl(leg)
        self._unwatch(leg)
        self.legs.pop(leg.uid, None)
        self.unmanaged.add(leg.uid)
        key = (leg.strategy_id, leg.leg_id)
        if self.latest.get(key) == leg.uid:
            del self.latest[key]
        if self.on_forget is not None:
            self.on_forget(leg.uid)

    @staticmethod
    def _owned(leg: Leg, strategy_uid: str, since_ms: int | None) -> bool:
        if not strategy_uid:
            return True
        if leg.strategy_uid:
            return leg.strategy_uid == strategy_uid
        return since_ms is None or (ms_of(leg.created_at) or 0) >= since_ms

    def _track_latest(self, leg: Leg) -> None:
        key = (leg.strategy_id, leg.leg_id)
        current = self.legs.get(self.latest.get(key, ""))
        if current is None or (current.cycle, current.created_at or "") <= (leg.cycle, leg.created_at or ""):
            self.latest[key] = leg.uid

    def _latest(self, strategy_id: str, leg_id: str) -> Leg | None:
        return self.legs.get(self.latest.get((strategy_id, leg_id), ""))

    def _strategy_legs(self, strategy_id: str) -> list[Leg]:
        return [leg for leg in self.legs.values() if leg.strategy_id == strategy_id]

    def in_flight(self, strategy_id: str | None) -> bool:
        for leg in self.legs.values():
            if strategy_id and leg.strategy_id != strategy_id:
                continue
            if leg.final:
                continue
            for account in leg.accounts:
                if any(not order.final for order in account.orders):
                    return True
        return False

    def _leg(self, request: dict[str, Any]) -> Leg:
        uid = str(request.get("uid") or "")
        leg = self.legs.get(uid)
        if leg is None:
            raise LegError(f"There is no leg {uid or '(no uid given)'}.")
        return leg

    def _unwatch(self, leg: Leg) -> None:
        for index_name, key in leg.watching:
            index = getattr(self, index_name)
            legs = index.get(key)
            if legs is not None:
                legs.pop(leg.uid, None)
                if not legs:
                    del index[key]
        leg.watching = []

    def _watch(self, leg: Leg, index_name: str, key: str) -> None:
        getattr(self, index_name).setdefault(key, {})[leg.uid] = leg
        leg.watching.append((index_name, key))

    def _reindex(self, leg: Leg) -> None:
        self._unwatch(leg)
        price_index = "tick_watch" if leg.check == "tick" else "bar_watch"
        if leg.state == WT:
            if not leg.wait_frozen and leg.wait_trigger:
                self._watch(leg, price_index, leg.instrument)
            return
        if leg.state == DONE:
            if self._awaiting_stop(leg):
                self._watch(leg, "tick_watch", leg.instrument)
            return
        if leg.state != AP or not leg.position:
            return
        levels = (leg.sl_levels if leg.sl.get("isSL") else []) + (
            leg.target_levels if leg.target.get("isTarget") else []
        )
        if any(level.get("checkOn") == "hl" for level in levels) or (
            leg.sl.get("isSL") and leg.primary_sl is not None and risk.trailing_active(leg.trail)
        ):
            self._watch(leg, price_index, leg.instrument)
        if leg.underlying and any(level.get("isSpot") for level in levels):
            self._watch(leg, "spot_watch", leg.underlying)
