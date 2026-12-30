from __future__ import annotations

import logging
import uuid
from typing import Any

from core.messaging.messaging import UPDATES_NEW
from core.trading.position_check import PositionCheck

from ..config.manager import ALERT_COOLDOWN, CATEGORY, ORPHAN_EVERY_MS
from ..models.account import LegAccount
from ..models.leg import Leg
from ..models.states import STOP
from ..models.values import as_float, iso_ms, money, plural

log = logging.getLogger("volrix.legs")


class PositionsMixin:
    def set_position_check(self, value: PositionCheck) -> None:
        self.position_check = value
        if value.enabled:
            return
        self.position_reads.clear()
        self.position_failures.clear()
        self.position_blind.clear()
        for leg in self.legs.values():
            for account in leg.accounts:
                if account.broker_mismatch is not None:
                    account.broker_mismatch = None
                    self._emit(
                        leg,
                        "note",
                        f"Account {account.account_id}: the position check is off, so the broker-differs flag "
                        "is cleared.",
                    )
        self._after()

    def position_accounts(self) -> list[int]:
        if not self.position_check.enabled:
            return []
        wanted: set[int] = set()
        for leg in self.legs.values():
            for account in leg.accounts:
                if account.held > 0 or account.broker_mismatch is not None:
                    wanted.add(account.account_id)
        now = self.clock()
        if now - self.orphans_checked_ms >= ORPHAN_EVERY_MS:
            self.orphans_checked_ms = now
            self.orphan_due = set(self._traded_today())
            wanted |= self.orphan_due
        for account_id in [a for a in self.position_failures if a not in wanted]:
            self.position_failures.pop(account_id)
        for account_id in [a for a in self.position_blind if a not in wanted]:
            self.position_blind.pop(account_id)
        return sorted(wanted)

    def on_positions(self, account_id: int, reply: dict[str, Any], now: int | None = None) -> None:
        now = self.clock() if now is None else now
        try:
            self._positions(account_id, reply, now)
        except Exception:
            log.exception("Checking the positions of account %s failed", account_id)
        self._after()

    def _positions(self, account_id: int, reply: dict[str, Any], now: int) -> None:
        if not self.position_check.enabled:
            return
        if reply.get("state") != "ok":
            reason = (
                str(reply.get("error") or "").strip()
                or f"the read answered {reply.get('state') or 'nothing'}"
            )
            self._position_unreadable(account_id, reason, now)
            return
        read_at = now - int(reply.get("age_ms") or 0)
        rows = [row for row in reply.get("positions") or [] if isinstance(row, dict)]
        if any(not row.get("instrument") and int(row.get("net_qty") or 0) for row in rows):
            log.warning(
                "Account %s has a position the engine can't name; its positions aren't checked", account_id
            )
            self._position_unreadable(account_id, "the broker shows a position Volrix can't name", now)
            return
        self.position_failures.pop(account_id, None)
        if account_id in self.position_blind:
            self._position_readable(account_id, now)
        broker: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            broker.setdefault(str((row.get("instrument") or {}).get("key") or ""), []).append(row)
        same = {account_id, *(int(i) for i in reply.get("same_login") or [])}
        groups: dict[str, list[tuple[Leg, LegAccount]]] = {}
        for leg in self.legs.values():
            for account in leg.accounts:
                if account.account_id in same and (account.held > 0 or account.broker_mismatch is not None):
                    groups.setdefault(leg.instrument, []).append((leg, account))
        for instrument, members in groups.items():
            self._position_check(
                account_id, same, instrument, members, broker.get(instrument, []), read_at, now
            )
        if account_id in self.orphan_due:
            self.orphan_due.discard(account_id)
            by_account = self._traded_today()
            traded: dict[str, list[tuple[Leg, LegAccount]]] = {}
            for other in sorted(same):
                for instrument, members in by_account.get(other, {}).items():
                    traded.setdefault(instrument, []).extend(members)
            for instrument, members in traded.items():
                if instrument not in groups:
                    self._orphan_check(same, instrument, members, broker.get(instrument, []), read_at, now)

    def _traded_today(self) -> dict[int, dict[str, list[tuple[Leg, LegAccount]]]]:
        found: dict[int, dict[str, list[tuple[Leg, LegAccount]]]] = {}
        for leg in self.legs.values():
            for account in leg.accounts:
                if any(o.filled > 0 and o.sent_at and self._made_today(o.sent_at) for o in account.orders):
                    found.setdefault(account.account_id, {}).setdefault(leg.instrument, []).append(
                        (leg, account)
                    )
        return found

    def _orphan_check(self, same, instrument, members, rows, read_at: int, now: int) -> None:
        account_id = members[0][1].account_id
        key = (account_id, instrument)
        if any(row.get("quantity_unit") == "broker" for row in rows):
            return
        theirs = sum(int(row.get("net_qty") or 0) for row in rows)
        if theirs == 0:
            self.orphans.discard(key)
            return
        if key in self.orphans or self._position_busy(same, instrument, members, read_at):
            return
        self.orphans.add(key)
        first = members[0][0]
        name = first.symbol or instrument
        legs = sorted({f"{leg.strategy_name or 'Strategy'} {leg.label}" for leg, _ in members})
        text = (
            f"Account {account_id}: the broker shows {self._net_text(theirs, first.unit)} of {name} but no leg "
            f"holds it. Legs that traded it today: {'; '.join(legs)}. Close it at the broker if it shouldn't "
            "be open; the legs don't act on it."
        )
        log.warning("Account %s: %s open at the broker with no leg holding it (%s)", account_id, name, theirs)
        for leg, _ in members:
            self._emit(leg, "note", text)
        self.publish(
            UPDATES_NEW,
            {
                "level": "critical",
                "category": CATEGORY,
                "title": f"Account {account_id}: {name} is open at the broker with no leg",
                "message": text,
                "dedupe_key": f"positions-orphan:{account_id}:{instrument}:{now}",
                "cooldown": ALERT_COOLDOWN,
                "at": iso_ms(now),
                "account_id": account_id,
            },
            f"u:{uuid.uuid4().hex}",
        )

    def _position_unreadable(self, account_id: int, reason: str, now: int) -> None:
        failures = self.position_failures.get(account_id, 0) + 1
        self.position_failures[account_id] = failures
        if failures < self.position_check.unreadable_reads or account_id in self.position_blind:
            return
        self.position_blind[account_id] = now
        legs = sorted(
            {
                f"{leg.strategy_name or 'Strategy'} {leg.label} ({leg.symbol or leg.instrument})"
                for leg in self.legs.values()
                for account in leg.accounts
                if account.account_id == account_id and account.held > 0
            }
        )
        reason = reason.rstrip(".")
        text = (
            f"Account {account_id}: the position check couldn't read the positions at the broker "
            f"{plural(failures, 'times')} in a row ({reason}). Until it can, a position closed or changed at "
            "the broker raises no broker-differs alert"
        )
        text += f". Legs holding there: {'; '.join(legs)}." if legs else "."
        log.warning("Account %s: positions unreadable %d times in a row (%s)", account_id, failures, reason)
        self.publish(
            UPDATES_NEW,
            {
                "level": "warning",
                "category": CATEGORY,
                "title": f"Account {account_id}: positions can't be checked",
                "message": text,
                "dedupe_key": f"positions-read:{account_id}:{now}",
                "cooldown": ALERT_COOLDOWN,
                "at": iso_ms(now),
                "account_id": account_id,
            },
            f"u:{uuid.uuid4().hex}",
        )

    def _position_readable(self, account_id: int, now: int) -> None:
        since = self.position_blind.pop(account_id)
        log.info("Account %s: positions readable again", account_id)
        self.publish(
            UPDATES_NEW,
            {
                "level": "info",
                "category": CATEGORY,
                "title": f"Account {account_id}: positions can be checked again",
                "message": f"Account {account_id}: the position check reads the positions at the broker again.",
                "dedupe_key": f"positions-read:{account_id}:{since}:ok",
                "cooldown": ALERT_COOLDOWN,
                "at": iso_ms(now),
                "account_id": account_id,
            },
            f"u:{uuid.uuid4().hex}",
        )

    def _position_busy(self, same: set[int], instrument: str, members, read_at: int) -> bool:
        for _, account in members:
            for order in account.orders:
                if order.kind != STOP and not order.final and not order.scheduled:
                    return True
        settle = self.position_check.settle_seconds * 1000
        moves = [self.position_moved.get((account_id, instrument)) for account_id in same]
        return any(moved is not None and read_at < moved + settle for moved in moves)

    def _position_check(self, account_id, same, instrument, members, rows, read_at: int, now: int) -> None:
        key = (account_id, instrument)
        if any(row.get("quantity_unit") == "broker" for row in rows):
            return
        if self._position_busy(same, instrument, members, read_at):
            self.position_reads.pop(key, None)
            return
        ours = sum(leg.sign * account.held for leg, account in members)
        theirs = sum(int(row.get("net_qty") or 0) for row in rows)
        flagged = [(leg, account) for leg, account in members if account.broker_mismatch is not None]
        if ours == theirs:
            self.position_reads.pop(key, None)
            if flagged:
                self._position_resolved(instrument, flagged, theirs)
            return
        seen = self.position_reads.get(key, 0) + 1
        self.position_reads[key] = seen
        if seen < self.position_check.reads or flagged:
            return
        averages = [row.get("net_avg") for row in rows if int(row.get("net_qty") or 0)]
        average = as_float(averages[0]) if len(averages) == 1 else None
        holding = [(leg, account) for leg, account in members if account.held > 0]
        self._position_mismatch(instrument, holding, ours, theirs, average, now)

    def _net_text(self, net: int, unit: str) -> str:
        if net == 0:
            return "nothing"
        return f"{'BUY' if net > 0 else 'SELL'} {plural(abs(net), unit)}"

    def _position_mismatch(self, instrument, holding, ours, theirs, average, now) -> None:
        account_id = holding[0][1].account_id
        first = holding[0][0]
        name = first.symbol or instrument
        unit = first.unit
        who = f"Account {account_id}"
        broker = self._net_text(theirs, unit) + (
            f" at an average of {money(average)}" if average is not None else ""
        )
        mismatch = {
            "instrument": instrument,
            "symbol": name,
            "legs_net": ours,
            "broker_net": theirs,
            "broker_avg": average,
            "since_ms": now,
        }
        legs = []
        stops = []
        for leg, account in holding:
            side = leg.entry_side
            where = f" on account {account.account_id}" if account.account_id != account_id else ""
            legs.append(
                f"{leg.strategy_name or 'Strategy'} {leg.label}{where} ({side} {plural(account.held, unit)}, entry "
                f"{money(account.entry_avg)})"
            )
            for order in account.live_stops():
                if not order.cancel:
                    stops.append(
                        f"{order.intent_id} ({order.side} {plural(order.pending, unit)}, trigger "
                        f"{money(order.trigger_price)})"
                    )
        last = self.last(instrument)
        text = (
            f"{who}: our legs hold {self._net_text(ours, unit)} of {name} but the broker shows {broker}. "
            f"Legs: {'; '.join(legs)}. If the position was closed at the broker (by you, an auto square-off "
            f"or a liquidation), use Mark flat on the leg's account so the leg stops acting on it"
        )
        if last is not None:
            text += f" (the last price {money(last)} can be the exit price if you don't know yours)"
        text += "; if it should still be open, enter or exit by hand at the broker to match and then check the legs."
        if stops:
            text += (
                f" Our stop order{'s' if len(stops) > 1 else ''} {', '.join(stops)} still work at the broker and "
                f"would open a new position if triggered: cancel at the broker, or Mark flat, which cancels them."
            )
        text += " Exits and stops here still act on what the legs hold."
        for leg, account in holding:
            account.broker_mismatch = dict(mismatch)
            self._emit(leg, "account", text)
        self.publish(
            UPDATES_NEW,
            {
                "level": "critical",
                "category": CATEGORY,
                "title": f"{who}: {name} differs at the broker",
                "message": text,
                "dedupe_key": f"positions:{account_id}:{instrument}:{now}",
                "cooldown": ALERT_COOLDOWN,
                "at": iso_ms(now),
                "account_id": account_id,
            },
            f"u:{uuid.uuid4().hex}",
        )

    def _position_resolved(self, instrument, flagged, theirs) -> None:
        account_id = flagged[0][1].account_id
        first = flagged[0][0]
        name = first.symbol or instrument
        since = flagged[0][1].broker_mismatch.get("since_ms")
        text = (
            f"Account {account_id}: the broker and our legs agree again on {name} "
            f"({self._net_text(theirs, first.unit)})"
        )
        for leg, account in flagged:
            account.broker_mismatch = None
            self._emit(leg, "note", text + ".")
        self.publish(
            UPDATES_NEW,
            {
                "level": "info",
                "category": CATEGORY,
                "title": f"Account {account_id}: {name} matches the broker again",
                "message": text + ".",
                "dedupe_key": f"positions:{account_id}:{instrument}:{since}:ok",
                "cooldown": ALERT_COOLDOWN,
                "at": iso_ms(self.clock()),
                "account_id": account_id,
            },
            f"u:{uuid.uuid4().hex}",
        )
