from __future__ import annotations

import copy
from typing import Any

from core.trading.levels import nearest_level

from ..models.errors import LegError
from ..models.leg import Leg
from ..models.states import AP, DONE, NP
from ..models.values import money, whole
from . import risk


class ModifyMixin:
    def _op_modify(self, request: dict[str, Any]) -> dict[str, Any]:
        leg = self._leg(request)
        leg.styles.clear()
        what = request.get("what")
        if what not in ("SL", "target"):
            raise LegError("what must be SL or target.")
        value = risk.number(request.get("value"))
        if value is None or value <= 0:
            raise LegError("The new level must be a positive number.")
        index = whole(request.get("index") if request.get("index") is not None else 0, "index", 0)
        rules = leg.sl_levels if what == "SL" else leg.target_levels
        if index < len(rules) and not rules[index]["isSpot"]:
            value = nearest_level(value, leg.level_tick)
            if value <= 0:
                raise LegError("The new level rounds to zero.")
        reset_trail = request.get("reset_trail", True) is not False
        trail_from = self._trail_from(leg, request)
        force = bool(request.get("force"))
        if leg.state == DONE:
            raise LegError(f"{leg.label} is already done.")
        changed = False
        old = None
        looser: list[float] = []
        if leg.position:
            if what == "SL":
                if index < len(leg.sl_levels) and leg.sl.get("isSL"):
                    old = leg.sl_levels[index]["value"]
                    tighter = value < old if leg.side == "sell" else value > old
                    if tighter or force:
                        changed = True
                        leg.sl_levels[index].pop("trail_raw", None)
                        leg.sl_levels[index]["value"] = value
                        if reset_trail and leg.primary_sl == index:
                            leg.trail_ref = leg.level_base if trail_from is None else trail_from
                    else:
                        looser.append(old)
            elif index < len(leg.target_levels) and leg.target.get("isTarget"):
                old = leg.target_levels[index]["value"]
                changed = True
                leg.target_levels[index]["value"] = value
        moved = (
            self._modify_accounts(leg, what, index, value, force, reset_trail, looser, trail_from)
            if leg.position
            else []
        )
        if changed or moved:
            label = "Stop-loss" if what == "SL" else "Target"
            head = (
                f"{label} {index + 1} moved from {money(old)} to {money(value)}"
                if changed
                else f"{label} {index + 1} set to {money(value)}"
            )
            if moved:
                head += f" in {', '.join(moved)}"
            tail = "".join(f"; {note}" for note in self._sync_stops(leg))
            self._emit(leg, "modified", f"{head}{tail}.")
        reply: dict[str, Any] = {"ok": True, "leg": leg, "changed": changed or bool(moved)}
        if not (changed or moved):
            reply["refused"] = self._modify_refused(leg, what, index, value, looser)
        return reply

    def _trail_from(self, leg: Leg, request: dict[str, Any]) -> float | None:
        if request.get("trail_from") != "price":
            return None
        price = self.last(leg.instrument)
        if price is None or not risk.trailing_active(leg.trail):
            return None
        return risk.trail_step(leg.trail, leg.side, price, 0.0)[0]

    def _modify_refused(self, leg: Leg, what: str, index: int, value: float, looser: list[float]) -> str:
        label = "stop-loss" if what == "SL" else "target"
        if not leg.position:
            return f"{leg.label} hasn't entered yet, so its {label} can't be changed."
        if looser:
            now = ", ".join(money(level) for level in sorted(set(looser)))
            return (
                f"The new stop-loss {money(value)} is looser than the current {now}, so nothing changed; send "
                f"force: true to loosen it."
            )
        rules = leg.sl if what == "SL" else leg.target
        if not rules.get("isSL" if what == "SL" else "isTarget"):
            return f"{leg.label} has no {label}."
        return f"{leg.label} has no {label} {index + 1}."

    def _modify_accounts(
        self,
        leg: Leg,
        what: str,
        index: int,
        value: float,
        force: bool,
        reset_trail: bool,
        looser: list[float] | None = None,
        trail_from: float | None = None,
    ) -> list[str]:
        if not self._by_fill(leg):
            return []
        moved = []
        for account in leg.accounts:
            if not self._account_in(account):
                continue
            levels = account.levels
            if what == "SL":
                rules = levels.get("sl_levels") or []
                if index >= len(rules) or not leg.sl.get("isSL"):
                    continue
                old = rules[index]["value"]
                tighter = value < old if leg.side == "sell" else value > old
                if not (tighter or force):
                    if looser is not None:
                        looser.append(old)
                    continue
                rules[index].pop("trail_raw", None)
                rules[index]["value"] = value
                if reset_trail and levels.get("primary_sl") == index:
                    levels["trail_ref"] = levels.get("entry") if trail_from is None else trail_from
            else:
                rules = levels.get("target_levels") or []
                if index >= len(rules) or not leg.target.get("isTarget"):
                    continue
                rules[index]["value"] = value
            moved.append(self._who(account))
        return moved

    def _op_trail_ref(self, request: dict[str, Any]) -> dict[str, Any]:
        leg = self._leg(request)
        value = risk.number(request.get("value"))
        if value is None:
            raise LegError("The trailing reference must be a number.")
        if leg.state == DONE:
            raise LegError(f"{leg.label} is already done.")
        if not leg.position:
            raise LegError(f"{leg.label} hasn't entered yet.")
        leg.trail_ref = value
        if self._by_fill(leg):
            for account in leg.accounts:
                if self._account_in(account):
                    account.levels["trail_ref"] = value
        self._emit(leg, "modified", f"Trailing reference set to {money(value)}.")
        return {"ok": True, "leg": leg}

    def _op_set_risk(self, request: dict[str, Any]) -> dict[str, Any]:
        leg = self._leg(request)
        leg.styles.clear()
        if leg.state == DONE:
            raise LegError(f"{leg.label} is already done.")
        given = [name for name in ("sl", "target", "trail") if name in request]
        if not given:
            raise LegError("Give sl, target or trail.")
        sl = copy.deepcopy(risk.check_sl(request["sl"])) if "sl" in request else leg.sl
        target = copy.deepcopy(risk.check_target(request["target"])) if "target" in request else leg.target
        trail = copy.deepcopy(risk.check_trail(request["trail"])) if "trail" in request else leg.trail
        leg.sl, leg.target, leg.trail = sl, target, trail
        rebuilt = []
        if leg.position:
            self._levels(leg)
            leg.state = AP if (leg.sl.get("isSL") or leg.target.get("isTarget")) else NP
            if self._by_fill(leg):
                for account in leg.accounts:
                    if self._account_in(account):
                        note = self._account_levels(leg, account)
                        if note:
                            rebuilt.append(note)
        self._reindex(leg)
        names = {"sl": "stop-loss", "target": "target", "trail": "trailing stop"}
        tail = "".join(f"; {note}" for note in rebuilt + self._sync_stops(leg))
        self._emit(leg, "modified", f"Risk rules replaced ({', '.join(names[n] for n in given)}){tail}.")
        return {"ok": True, "leg": leg}
