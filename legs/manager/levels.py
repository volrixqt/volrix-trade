from __future__ import annotations

import logging
from typing import Any

from core.trading.levels import nearest_level, round_levels

from ..config.manager import TRAIL_EVENT_MS
from ..models.account import LegAccount
from ..models.leg import Leg
from ..models.states import AP, DONE, WT
from ..models.values import money, plural, seconds
from . import risk

log = logging.getLogger("volrix.legs")


class LevelsMixin:
    def _on_price(self, leg: Leg, price: float) -> None:
        if leg.state == WT:
            if not leg.wait_frozen and leg.wait_trigger and risk.wait_crossed(leg.wait_trigger, price):
                self._trigger(leg, price)
        elif leg.state == AP and leg.position:
            if self._by_fill(leg):
                self._check_accounts(leg, price)
                if leg.state == AP:
                    self._trail(leg, price)
            else:
                self._check_levels(leg, price)
            if leg.state == AP and any(a.stopped or a.level_out for a in leg.accounts):
                self._chase_jumped(leg, price)
        elif leg.state == DONE:
            self._chase_jumped(leg, price)

    def _check_levels(self, leg: Leg, price: float) -> None:
        sell = leg.side == "sell"
        if leg.sl.get("isSL"):
            for index, level in enumerate(leg.sl_levels):
                if level.get("checkOn") != "hl":
                    continue
                value = level["value"]
                if (price >= value) if sell else (price <= value):
                    self._hit(leg, "sl", index, price)
                    return
        if leg.state != AP:
            return
        if leg.target.get("isTarget"):
            for index, level in enumerate(leg.target_levels):
                if level.get("checkOn") != "hl":
                    continue
                value = level["value"]
                if (price <= value) if sell else (price >= value):
                    self._hit(leg, "target", index, price)
                    return
        if leg.state == AP:
            self._trail(leg, price)

    def _check_spot(self, leg: Leg, spot: float) -> None:
        if leg.state != AP or not leg.position:
            return
        if self._by_fill(leg):
            self._check_accounts_spot(leg, spot)
            return
        up = leg.spot_up
        if leg.sl.get("isSL"):
            for index, level in enumerate(leg.sl_levels):
                if not level.get("isSpot"):
                    continue
                if (spot <= level["value"]) if up else (spot >= level["value"]):
                    self._hit(leg, "sl", index, self.last(leg.instrument), spot=spot)
                    return
        if leg.state != AP:
            return
        if leg.target.get("isTarget"):
            for index, level in enumerate(leg.target_levels):
                if not level.get("isSpot"):
                    continue
                if (spot >= level["value"]) if up else (spot <= level["value"]):
                    self._hit(leg, "target", index, self.last(leg.instrument), spot=spot)
                    return

    def _trail(self, leg: Leg, price: float) -> None:
        if not leg.sl.get("isSL") or not leg.trail.get("isTrailSL"):
            return
        index = leg.primary_sl
        if index is None or index >= len(leg.sl_levels) or leg.sl_levels[index].get("isSpot"):
            return
        base = leg.level_base
        if base is None or leg.trail_ref is None:
            return
        level = leg.sl_levels[index]
        ref, moved = risk.trail(
            leg.trail,
            leg.side,
            level.get("trail_raw", level["value"]),
            base,
            leg.trail_ref,
            price,
            leg.level_tick,
        )
        leg.trail_ref = ref
        if moved is None:
            return
        if leg.level_tick:
            level["trail_raw"] = moved
            moved = nearest_level(moved, leg.level_tick)
            if moved == level["value"]:
                return
        level["value"] = moved
        now = self.clock()
        notes = self._sync_stops(leg, now=now)
        if notes or now - leg.trail_emitted_ms >= TRAIL_EVENT_MS:
            self._emit_trail(leg, now, notes)
        else:
            leg.trail_due = True

    def _emit_trail(self, leg: Leg, now: int, notes: list[str] | None = None) -> None:
        leg.trail_emitted_ms = now
        level = leg.sl_levels[leg.primary_sl] if leg.primary_sl is not None else {}
        tail = "".join(f"; {note}" for note in notes or [])
        text = (
            f"Trailing stop moved to {money(level.get('value'))}; it moves again when the price reaches "
            f"{money(leg.trail_ref)}"
        )
        if self._by_fill(leg):
            own = []
            for account in leg.accounts:
                if not self._account_in(account):
                    continue
                index, levels = self._primary(leg, account)
                if index is not None and 0 <= index < len(levels):
                    own.append(
                        f"{self._who(account)}'s own stop is at {money(levels[index]['value'])} and moves "
                        f"again at {money(account.levels.get('trail_ref'))}"
                    )
            text = (
                f"Trailing stop moved: the leg's stop from its reference price is at {money(level.get('value'))}"
                + "".join(f"; {item}" for item in own)
            )
        self._emit(leg, "trail", f"{text}{tail}.")

    def _hit(
        self,
        leg: Leg,
        kind: str,
        index: int,
        price: float | None,
        spot: float | None = None,
        lead: str | None = None,
        level: dict[str, Any] | None = None,
    ) -> None:
        if level is None:
            level = (leg.sl_levels if kind == "sl" else leg.target_levels)[index]
        remark = risk.exit_remark("SL Hit" if kind == "sl" else "Target Hit", level)
        if kind == "sl":
            leg.hit_sl = index
        else:
            leg.hit_target = index
        everything = leg.squareoff == "all"
        if everything:
            leg.reentry_frozen = True
        seen = f"underlying at {money(spot)}" if spot is not None else f"price {money(price)}"
        self._exit(
            leg,
            reason=kind,
            remark=remark,
            price=price,
            kind=kind,
            lead=lead or f"{remark}: level {money(level['value'])}, {seen}",
        )
        if everything:
            self._squareoff_others(leg, f"{leg.label}: {remark}")
        elif isinstance(leg.squareoff, list):
            for leg_id in leg.squareoff:
                other = self._latest(leg.strategy_id, str(leg_id))
                if other is None or other is leg or other.state == DONE:
                    continue
                self._exit(
                    other,
                    reason="squareoff",
                    remark=f"Square off: {leg.label} {remark}",
                    kind="exit",
                    lead=f"Squared off because {leg.label} hit: {remark}",
                )

    def _levels(self, leg: Leg) -> None:
        price = leg.entry_price
        base = leg.level_base
        if price is None or base is None:
            leg.sl_levels, leg.target_levels, leg.primary_sl, leg.trail_ref = [], [], None, None
            return
        spot_up = leg.spot_up
        leg.sl_levels = risk.sl_levels(leg.sl, leg.side, base, leg.qty, leg.entry_spot, spot_up)
        leg.target_levels = risk.target_levels(leg.target, leg.side, base, leg.qty, leg.entry_spot, spot_up)
        round_levels(leg.sl_levels, leg.target_levels, leg.level_tick)
        flagged = risk.flag_past_entry(leg.sl_levels, price, leg.side, "SL")
        flagged += risk.flag_past_entry(leg.target_levels, price, leg.side, "target")
        if flagged:
            log.warning(
                "Leg %s %s: %d level(s) already past the entry price %s", leg.uid, leg.label, flagged, price
            )
        leg.primary_sl = risk.primary_sl(leg.sl_levels, leg.side)
        leg.trail_ref = base

    def _account_in(self, account: LegAccount) -> bool:
        return bool(account.levels) and not account.level_out and not account.closed_out

    def _account_levels(self, leg: Leg, account: LegAccount) -> str | None:
        entry = account.entry_avg
        if entry is None:
            return None
        spot_up = leg.spot_up
        sl = risk.sl_levels(leg.sl, leg.side, entry, leg.qty, leg.entry_spot, spot_up)
        target = risk.target_levels(leg.target, leg.side, entry, leg.qty, leg.entry_spot, spot_up)
        round_levels(sl, target, leg.level_tick)
        risk.flag_past_entry(sl, entry, leg.side, "SL")
        risk.flag_past_entry(target, entry, leg.side, "target")
        account.levels = {
            "entry": entry,
            "sl_levels": sl,
            "target_levels": target,
            "primary_sl": risk.primary_sl(sl, leg.side),
            "trail_ref": entry,
            "hit_sl": None,
            "hit_target": None,
            "exit_reason": None,
            "exit_price": None,
            "exit_at_ms": None,
        }
        shown = []
        if leg.sl.get("isSL") and sl:
            shown.append("stop " + ", ".join(money(level["value"]) for level in sl))
        if leg.target.get("isTarget") and target:
            shown.append("target " + ", ".join(money(level["value"]) for level in target))
        detail = f": {'; '.join(shown)}" if shown else ""
        return f"{self._who(account)}: its levels are worked out from its entry fill {money(entry)}{detail}"

    def _check_accounts(self, leg: Leg, price: float) -> None:
        sell = leg.side == "sell"
        for account in list(leg.accounts):
            if leg.state != AP:
                return
            if not self._account_in(account):
                continue
            levels = account.levels
            hit = None
            if leg.sl.get("isSL"):
                for index, level in enumerate(levels.get("sl_levels") or []):
                    if level.get("checkOn") != "hl":
                        continue
                    if (price >= level["value"]) if sell else (price <= level["value"]):
                        hit = ("sl", index)
                        break
            if hit is None and leg.target.get("isTarget"):
                for index, level in enumerate(levels.get("target_levels") or []):
                    if level.get("checkOn") != "hl":
                        continue
                    if (price <= level["value"]) if sell else (price >= level["value"]):
                        hit = ("target", index)
                        break
            if hit is not None:
                self._account_hit(leg, account, hit[0], hit[1], price)
            else:
                self._trail_account(leg, account, price)

    def _check_accounts_spot(self, leg: Leg, spot: float) -> None:
        up = leg.spot_up
        for account in list(leg.accounts):
            if leg.state != AP:
                return
            if not self._account_in(account):
                continue
            levels = account.levels
            hit = None
            if leg.sl.get("isSL"):
                for index, level in enumerate(levels.get("sl_levels") or []):
                    if level.get("isSpot") and ((spot <= level["value"]) if up else (spot >= level["value"])):
                        hit = ("sl", index)
                        break
            if hit is None and leg.target.get("isTarget"):
                for index, level in enumerate(levels.get("target_levels") or []):
                    if level.get("isSpot") and ((spot >= level["value"]) if up else (spot <= level["value"])):
                        hit = ("target", index)
                        break
            if hit is not None:
                self._account_hit(leg, account, hit[0], hit[1], self.last(leg.instrument), spot=spot)

    def _trail_account(self, leg: Leg, account: LegAccount, price: float) -> None:
        if not leg.sl.get("isSL") or not leg.trail.get("isTrailSL"):
            return
        levels = account.levels
        index = levels.get("primary_sl")
        sl = levels.get("sl_levels") or []
        if index is None or index >= len(sl) or sl[index].get("isSpot"):
            return
        if levels.get("entry") is None or levels.get("trail_ref") is None:
            return
        level = sl[index]
        ref, moved = risk.trail(
            leg.trail,
            leg.side,
            level.get("trail_raw", level["value"]),
            levels["entry"],
            levels["trail_ref"],
            price,
            leg.level_tick,
        )
        levels["trail_ref"] = ref
        if moved is None:
            return
        if leg.level_tick:
            level["trail_raw"] = moved
            moved = nearest_level(moved, leg.level_tick)
            if moved == level["value"]:
                return
        level["value"] = moved
        now = self.clock()
        notes = self._sync_stops(leg, [account], now)
        if notes or now - leg.trail_emitted_ms >= TRAIL_EVENT_MS:
            self._emit_trail(leg, now, notes)
        else:
            leg.trail_due = True

    def _account_hit(
        self,
        leg: Leg,
        account: LegAccount,
        kind: str,
        index: int,
        price: float | None,
        spot: float | None = None,
    ) -> None:
        now = self.clock()
        who = self._who(account)
        levels = account.levels
        level = (levels["sl_levels"] if kind == "sl" else levels["target_levels"])[index]
        remark = risk.exit_remark("SL Hit" if kind == "sl" else "Target Hit", level)
        levels["exit_reason"] = kind
        levels["hit_sl" if kind == "sl" else "hit_target"] = index
        levels["exit_price"] = price
        levels["exit_at_ms"] = now
        account.closed_out = True
        account.exit_failed = False
        account.exit_tries = 0
        pending = 0
        for order in account.entries():
            if not order.final and not order.cancel:
                pending += 1
                self._cancel(leg, account, order, "exit")
        outcomes = self._account_stops_at_exit(leg, account, kind, now)
        delay_ms = self._delay_ms(leg, "exit")
        sent = self._reconcile(leg, account, None, delay_ms)
        seen = f"underlying at {money(spot)}" if spot is not None else f"price {money(price)}"
        parts = [
            f"{who}: {remark} at its own level {money(level['value'])} (its entry fill "
            f"{money(levels['entry'])}), {seen}"
        ]
        if sent:
            when = f" in {seconds(delay_ms)}" if delay_ms else ""
            parts.append(f"exiting {plural(sent, leg.unit)} there{when}")
        if "working" in outcomes:
            parts.append(
                f"its stop order is the exit and is chased if it isn't filled in {self._chase_after(leg):g} s"
            )
        if "chased" in outcomes:
            parts.append(
                "cancelling its stop order because it can't fill at its limit or wasn't triggered; what is "
                "left goes out as an exit once the cancel is final"
            )
        if "stopping" in outcomes:
            parts.append("cancelling its stop order first; the exit goes out once the cancel is final")
        if pending:
            parts.append("cancelling its pending entry")
        if not sent and not outcomes and not pending and not account.pending_exit:
            parts.append("nothing was held to exit")
        others = [a for a in leg.accounts if a is not account and not a.closed_out and (a.entered or a.busy)]
        if others:
            parts.append(f"the leg stays open in {plural(len(others), 'accounts')}")
        self._emit(leg, "account", "; ".join(parts) + ".")
        self._check_attention(leg)
        self._no_accounts_left(leg, account)

    def _fill_close(self, leg: Leg, account: LegAccount) -> None:
        levels = account.levels or {}
        kind = levels.get("exit_reason") or "sl"
        index = levels.get("hit_sl" if kind == "sl" else "hit_target")
        rules = levels.get("sl_levels" if kind == "sl" else "target_levels") or []
        level = rules[index] if index is not None and 0 <= index < len(rules) else None
        label = "SL Hit" if kind == "sl" else "Target Hit"
        remark = risk.exit_remark(label, level) if level else label
        price = levels.get("exit_price") if account.stopped else self.last(leg.instrument)
        how = "its stop order at the broker" if account.stopped else "its own level"
        lead = f"{remark}: the last account still in ({self._who(account)}) left at {how}" + (
            f" {money(level['value'])}" if level else ""
        )
        if level is None:
            self._exit(leg, reason=kind, remark=remark, price=price, kind=kind, lead=lead)
            return
        self._hit(leg, kind, index, price, lead=lead, level=level)

    def _by_fill(self, leg: Leg) -> bool:
        return leg.execution.get("levels_from") == "fill"

    def _primary(self, leg: Leg, account: LegAccount | None) -> tuple[int | None, list[dict[str, Any]]]:
        if self._by_fill(leg):
            if account is None or not account.levels:
                return None, []
            return account.levels.get("primary_sl"), account.levels.get("sl_levels") or []
        return leg.primary_sl, leg.sl_levels
