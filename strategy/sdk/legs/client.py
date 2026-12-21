from __future__ import annotations

import copy
import datetime as dt
import secrets
import time
from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

from core.trading.levels import index_option_tick, nearest_level, round_levels
from strategy.sdk.legs import levels as lv

OPEN_STATES = ("AP", "NP")


class LegError(Exception):
    pass


class LegUnavailable(LegError):
    pass


class EntriesPaused(LegError):
    pass


@runtime_checkable
class LegClient(Protocol):
    def call(self, op: str, **fields: Any) -> dict: ...


def _now_iso(clock=None):
    moment = clock() if clock is not None else dt.datetime.now(dt.UTC)
    return moment.astimezone(dt.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class FakeLegClient:
    def __init__(
        self,
        prices: dict | None = None,
        price_source: Callable[[str], float | None] | None = None,
        clock: Callable[[], dt.datetime] | None = None,
    ):
        self.prices = dict(prices or {})
        self.price_source = price_source
        self.clock = clock
        self.calls: list[tuple[str, dict]] = []
        self.legs: dict[str, dict] = {}
        self.unavailable = False
        self._requests: dict[str, dict] = {}
        self._replies: dict[str, dict] = {}
        self._failures: list[tuple[str, str]] = []

    def call(self, op: str, **fields: Any) -> dict:
        cmd_id = fields.pop("cmd_id", None)
        if cmd_id is not None and cmd_id in self._replies:
            return copy.deepcopy(self._replies[cmd_id])
        self.calls.append((op, copy.deepcopy(fields)))
        if self.unavailable:
            raise LegUnavailable("The leg handler isn't running.")
        self._fail(op)
        handler = getattr(self, f"_op_{op}", None)
        if handler is None:
            raise LegError(f"Unknown operation {op}.")
        reply = {"ok": True, **handler(**fields)}
        if cmd_id is not None:
            self._replies[cmd_id] = copy.deepcopy(reply)
        return copy.deepcopy(reply)

    def _fail(self, op):
        for index, (failing_op, message) in enumerate(self._failures):
            if failing_op == op:
                del self._failures[index]
                raise LegError(message)

    def fail_next(self, op: str, message: str) -> None:
        self._failures.append((op, message))

    def ops(self, name: str | None = None) -> list[tuple[str, dict]]:
        return [entry for entry in self.calls if name is None or entry[0] == name]

    def last(self, name: str) -> dict | None:
        found = self.ops(name)
        return found[-1][1] if found else None

    def set_price(self, key: str, price: float | None) -> None:
        if price is None:
            self.prices.pop(key, None)
        else:
            self.prices[key] = price

    def snapshot(self, uid: str) -> dict:
        return copy.deepcopy(self.legs[uid])

    def latest(self, leg_id: str, strategy_id: str | None = None) -> dict | None:
        found = [
            leg
            for leg in self.legs.values()
            if leg["leg_id"] == leg_id and (strategy_id is None or leg["strategy_id"] == strategy_id)
        ]
        return copy.deepcopy(max(found, key=lambda leg: leg["cycle"])) if found else None

    def cycles(self, leg_id: str) -> list[dict]:
        found = [leg for leg in self.legs.values() if leg["leg_id"] == leg_id]
        return copy.deepcopy(sorted(found, key=lambda leg: leg["cycle"]))

    def hit_sl(self, uid: str, price: float | None = None, index: int | None = None) -> dict:
        leg = self._leg(uid)
        self._require_open(leg)
        levels = leg["sl_levels"]
        if index is None:
            index = leg["primary_sl"] if leg["primary_sl"] is not None else 0
        if price is None:
            price = levels[index]["value"] if index < len(levels) else self._price(leg, leg["entry_price"])
        leg["hit_sl"] = index
        self._close(
            leg, price, "sl", f"SL Hit ({levels[index]['type'] if index < len(levels) else 'manual'})"
        )
        self._linked(leg)
        return copy.deepcopy(leg)

    def hit_target(self, uid: str, price: float | None = None, index: int = 0) -> dict:
        leg = self._leg(uid)
        self._require_open(leg)
        levels = leg["target_levels"]
        if price is None:
            price = levels[index]["value"] if index < len(levels) else self._price(leg, leg["entry_price"])
        leg["hit_target"] = index
        self._close(
            leg, price, "target", f"Target Hit ({levels[index]['type'] if index < len(levels) else 'manual'})"
        )
        self._linked(leg)
        return copy.deepcopy(leg)

    def trigger_wait(self, uid: str, price: float | None = None) -> dict:
        leg = self._leg(uid)
        if leg["state"] != "WT":
            raise LegError("The leg isn't waiting.")
        if price is None:
            price = leg["wait_trigger"]["value"]
        self._enter(leg, price, self._spot(leg))
        return copy.deepcopy(leg)

    def exit_external(self, uid: str, price: float | None = None, reason: str = "manual") -> dict:
        leg = self._leg(uid)
        self._close(leg, self._price(leg, leg["entry_price"]) if price is None else price, reason, reason)
        return copy.deepcopy(leg)

    def _leg(self, uid):
        leg = self.legs.get(uid)
        if leg is None:
            raise LegError(f"Unknown leg {uid}.")
        return leg

    def _require_open(self, leg):
        if leg["state"] not in OPEN_STATES:
            raise LegError("The leg isn't open.")

    def _price(self, leg, fallback=None):
        price = None
        if self.price_source is not None:
            price = self.price_source(leg["symbol"])
        if price is None:
            price = self.prices.get(leg["symbol"], self.prices.get(leg.get("instrument")))
        return fallback if price is None else float(price)

    def _spot(self, leg):
        underlying = leg.get("underlying")
        if underlying is None:
            return None
        value = self.price_source(underlying) if self.price_source is not None else None
        if value is None:
            value = self.prices.get(underlying)
        return None if value is None else float(value)

    def _touch(self, leg):
        leg["version"] += 1
        leg["updated_at"] = _now_iso(self.clock)

    def _sign(self, leg):
        return 1 if leg["side"] == "buy" else -1

    def _levels(self, leg):
        up = lv.spot_moves_up_for_profit(leg["side"], leg["segment"], leg.get("option_type"), leg["symbol"])
        price, spot = leg["entry_price"], leg["entry_spot"]
        leg["sl_levels"] = lv.sl_levels(leg["sl"], price, leg["side"], leg["qty"], spot, up)
        leg["target_levels"] = lv.target_levels(leg["target"], price, leg["side"], leg["qty"], spot, up)
        tick = index_option_tick(leg.get("underlying"), leg["segment"], leg.get("tick_size"))
        round_levels(leg["sl_levels"], leg["target_levels"], tick)
        leg["primary_sl"] = lv.primary_sl_index(leg["sl_levels"], leg["side"])
        leg["trail_ref"] = price

    def _enter(self, leg, price, spot):
        leg["entry_price"] = float(price)
        leg["entry_spot"] = spot
        leg["entry_at"] = _now_iso(self.clock)
        leg["wait_trigger"] = None
        self._levels(leg)
        protected = bool(leg["sl"].get("isSL") or leg["target"].get("isTarget"))
        leg["state"] = "AP" if protected else "NP"
        leg["position"] = True
        leg["phase"] = "open"
        leg["open_lots"] = leg["lots"]
        leg["ltp"] = float(price)
        leg["ltp_at_ms"] = int(time.time() * 1000)
        for account in leg["accounts"]:
            account.update(status="open", entered=account["lots"], entry_avg=float(price))
        self._touch(leg)

    def _close(self, leg, price, reason, remark):
        if leg["state"] == "WT":
            leg["state"] = "DONE"
            leg["phase"] = "closed"
            leg["final"] = True
            leg["exit_reason"] = "cancelled" if reason in ("strategy", "squareoff") else reason
            leg["exit_remark"] = remark
            leg["exit_at"] = _now_iso(self.clock)
            for account in leg["accounts"]:
                account.update(status="closed")
            self._touch(leg)
            return
        price = float(price)
        leg["booked_pnl"] = float(
            leg["booked_pnl"]
            + (price - leg["entry_price"]) * leg["open_lots"] * leg["lot_size"] * self._sign(leg)
        )
        leg["open_lots"] = 0
        leg["state"] = "DONE"
        leg["position"] = False
        leg["phase"] = "closed"
        leg["final"] = True
        leg["exit_price"] = price
        leg["exit_at"] = _now_iso(self.clock)
        leg["exit_reason"] = reason
        leg["exit_remark"] = remark
        leg["ltp"] = price
        for account in leg["accounts"]:
            account.update(status="closed", exited=account["entered"], exit_avg=price)
        self._touch(leg)

    def _linked(self, leg):
        squareoff = leg.get("squareoff")
        if squareoff == "all":
            for other in self._latest_of(leg["strategy_id"]):
                if other["uid"] == leg["uid"] or str(other["leg_id"]).startswith("order-"):
                    continue
                other["reentry_frozen"] = True
                other["wait_frozen"] = True
                other["ended"] = True
                if other["state"] != "DONE":
                    self._close(
                        other, self._price(other, other["entry_price"]), "squareoff", "Linked square-off"
                    )
        elif isinstance(squareoff, list):
            for other in self._latest_of(leg["strategy_id"]):
                if other["leg_id"] in squareoff and other["uid"] != leg["uid"] and other["state"] != "DONE":
                    self._close(
                        other, self._price(other, other["entry_price"]), "squareoff", "Linked square-off"
                    )

    def _latest_of(self, strategy_id, include_archived=False):
        latest = {}
        for leg in self.legs.values():
            if leg["strategy_id"] != strategy_id or (leg["archived"] and not include_archived):
                continue
            current = latest.get(leg["leg_id"])
            if current is None or leg["cycle"] > current["cycle"]:
                latest[leg["leg_id"]] = leg
        return sorted(latest.values(), key=lambda item: item["created_at"])

    def _new_cycle(self, request):
        cycle = 1 + max(
            (
                leg["cycle"]
                for leg in self.legs.values()
                if leg["leg_id"] == request["leg_id"] and leg["strategy_id"] == request["strategy_id"]
            ),
            default=0,
        )
        uid = secrets.token_hex(5)
        self._requests[uid] = copy.deepcopy(request)
        now = _now_iso(self.clock)
        execution = request.get("execution") or {}
        accounts = [
            {
                "account_id": account.get("account_id"),
                "multiplier": account.get("multiplier", 1),
                "lots": request["lots"] * account.get("multiplier", 1),
                "status": "entering",
                "entered": 0,
                "entry_avg": None,
                "exited": 0,
                "exit_avg": None,
                "pnl": None,
                "error": None,
                "stop_state": "none",
                "stopped": False,
                "orders": [],
            }
            for account in execution.get("accounts") or []
        ]
        leg = {
            **copy.deepcopy(request),
            "uid": uid,
            "cycle": cycle,
            "qty": request["lots"] * request["lot_size"],
            "state": "WT",
            "position": False,
            "phase": "waiting",
            "final": False,
            "attention": False,
            "mode": execution.get("mode", "live"),
            "entry_price": None,
            "entry_spot": None,
            "entry_at": None,
            "sl_levels": [],
            "target_levels": [],
            "primary_sl": None,
            "trail_ref": None,
            "wait_trigger": None,
            "hit_sl": None,
            "hit_target": None,
            "exit_price": None,
            "exit_at": None,
            "exit_reason": None,
            "exit_remark": None,
            "booked_pnl": 0.0,
            "open_lots": 0,
            "reentry_frozen": False,
            "ended": False,
            "wait_frozen": False,
            "ltp": None,
            "ltp_at_ms": None,
            "accounts": accounts,
            "created_at": now,
            "updated_at": now,
            "archived": False,
            "version": 0,
        }
        for key in ("sl", "target", "trail", "wait", "reentry_sl", "reentry_tg"):
            leg[key] = leg.get(key) or {}
        return leg

    def _start(self, leg):
        price = self._price(leg)
        if price is None:
            raise LegError(f"No live price for {leg['symbol']}: it isn't in the data stream.")
        if leg["wait"].get("isWT"):
            leg["wait_trigger"] = lv.wait_trigger(leg["wait"], price)
            leg["ltp"] = price
            self._touch(leg)
        else:
            self._enter(leg, price, self._spot(leg))
        self.legs[leg["uid"]] = leg

    def _op_ping(self):
        return {
            "service": "legs",
            "legs": len(self.legs),
            "open": sum(1 for leg in self.legs.values() if leg["state"] in OPEN_STATES),
        }

    def _op_add(self, leg):
        for name in ("strategy_id", "leg_id", "instrument", "symbol", "side", "lots", "lot_size"):
            if leg.get(name) in (None, ""):
                raise LegError(f"The leg has no {name}.")
        if not isinstance(leg["lots"], int) or leg["lots"] <= 0:
            raise LegError("Lots must be a positive whole number.")
        if leg["side"] not in ("buy", "sell"):
            raise LegError("Side must be buy or sell.")
        latest = self.latest(leg["leg_id"], leg["strategy_id"])
        if latest is not None and latest["state"] != "DONE":
            state = "waiting" if latest["state"] == "WT" else "open"
            raise LegError(
                f"Leg {latest['name'] or latest['leg_id']} is still {state}; exit it before adding it again."
            )
        snapshot = self._new_cycle(leg)
        self._start(snapshot)
        return {"leg": copy.deepcopy(snapshot)}

    def _op_add_many(self, strategy_id, legs):
        results = []
        for leg in legs:
            try:
                self._fail("add")
                snapshot = self._op_add(leg)["leg"]
            except LegError as exc:
                results.append({"ok": False, "error": str(exc)})
                continue
            price = snapshot["entry_price"] if snapshot["entry_price"] is not None else snapshot["ltp"]
            results.append({"ok": True, "leg": snapshot, "price": price})
        return {"results": results}

    def _op_sync(self, strategy_id):
        return {
            "legs": copy.deepcopy(self._latest_of(strategy_id)),
            "at_ms": int(time.time() * 1000),
        }

    def _op_exit(self, uid, remark=None, reason="strategy"):
        leg = self._leg(uid)
        if leg["state"] == "DONE":
            raise LegError("The leg is already closed.")
        if (reason or "strategy") != "manual":
            leg["ended"] = True
        self._close(leg, self._price(leg, leg["entry_price"]), reason or "strategy", remark or "")
        return {"leg": copy.deepcopy(leg)}

    def _op_partial_exit(self, uid, lots, remark=None):
        leg = self._leg(uid)
        self._require_open(leg)
        if not isinstance(lots, int) or lots <= 0:
            raise LegError("Lots must be a positive whole number.")
        if lots >= leg["open_lots"]:
            return self._op_exit(uid, remark=remark)
        price = self._price(leg, leg["entry_price"])
        leg["booked_pnl"] = float(
            leg["booked_pnl"] + (price - leg["entry_price"]) * lots * leg["lot_size"] * self._sign(leg)
        )
        leg["open_lots"] -= lots
        leg["ltp"] = price
        self._touch(leg)
        return {"leg": copy.deepcopy(leg)}

    def _op_modify(self, uid, what, value, index=0, reset_trail=True, force=False):
        leg = self._leg(uid)
        self._require_open(leg)
        levels = leg["sl_levels"] if what == "SL" else leg["target_levels"]
        if index < len(levels) and not levels[index]["isSpot"]:
            tick = index_option_tick(leg.get("underlying"), leg["segment"], leg.get("tick_size"))
            value = nearest_level(value, tick)
            if value <= 0:
                raise LegError("The new level rounds to zero.")
        changed = False
        if what == "SL":
            levels = leg["sl_levels"]
            if levels and index < len(levels):
                current = levels[index]["value"]
                tighter = value < current if leg["side"] == "sell" else value > current
                if leg["sl"].get("isSL") and (tighter or force):
                    levels[index]["value"] = value
                    changed = True
                    if reset_trail and leg["primary_sl"] == index:
                        leg["trail_ref"] = leg["entry_price"]
        elif what == "target":
            levels = leg["target_levels"]
            if levels and index < len(levels) and leg["target"].get("isTarget"):
                levels[index]["value"] = value
                changed = True
        else:
            raise LegError("What must be SL or target.")
        if changed:
            self._touch(leg)
        return {"leg": copy.deepcopy(leg), "changed": changed}

    def _op_trail_ref(self, uid, value):
        leg = self._leg(uid)
        self._require_open(leg)
        leg["trail_ref"] = value
        self._touch(leg)
        return {"leg": copy.deepcopy(leg)}

    def _op_set_risk(self, uid, sl=None, target=None, trail=None):
        leg = self._leg(uid)
        for key, value in (("sl", sl), ("target", target), ("trail", trail)):
            if value is not None:
                leg[key] = value
        if leg["entry_price"] is not None:
            self._levels(leg)
        self._touch(leg)
        return {"leg": copy.deepcopy(leg)}

    def _op_stop_reentry(self, uid, freeze_wait=True, cancel_wait=True):
        leg = self._leg(uid)
        leg["reentry_frozen"] = True
        if freeze_wait:
            leg["wait_frozen"] = True
            if cancel_wait and leg["state"] == "WT":
                self._close(leg, None, "cancelled", "Wait cancelled")
        self._touch(leg)
        return {"leg": copy.deepcopy(leg)}

    def _op_reenter(self, uid):
        leg = self._leg(uid)
        if leg["state"] != "DONE":
            raise LegError("Only a closed leg can be re-entered.")
        if leg.get("ended"):
            raise LegError("The strategy has already ended this leg, so it can't be re-entered.")
        request = copy.deepcopy(self._requests[uid])
        request.update({key: copy.deepcopy(leg[key]) for key in ("sl", "target", "trail")})
        request["wait"] = {**(request.get("wait") or {}), "isWT": False}
        snapshot = self._new_cycle(request)
        self._start(snapshot)
        return {"leg": copy.deepcopy(snapshot)}

    def _op_end(self, uid):
        leg = self._leg(uid)
        if leg["state"] != "DONE":
            raise LegError("The leg is still open; exit it instead.")
        if not leg.get("ended"):
            leg["ended"] = True
            self._touch(leg)
        return {"leg": copy.deepcopy(leg)}

    def _op_squareoff(self, strategy_id, remark=None, reason="squareoff"):
        closed = []
        for leg in self._latest_of(strategy_id):
            leg["ended"] = True
            if leg["state"] != "DONE":
                self._close(leg, self._price(leg, leg["entry_price"]), reason or "squareoff", remark or "")
                closed.append(copy.deepcopy(leg))
        return {"legs": closed}

    def _op_archive(self, strategy_id, uids=None):
        count = 0
        for leg in self.legs.values():
            if leg["strategy_id"] != strategy_id or leg["archived"]:
                continue
            if (uids is None and leg["final"]) or (uids is not None and leg["uid"] in uids):
                leg["archived"] = True
                count += 1
        return {"count": count}

    def _op_stops(self, strategy_id, until_ms=None):
        return {"legs": []}

    def _op_account_exit(self, uid, account_id):
        return {"leg": copy.deepcopy(self._leg(uid))}

    def _op_account_retry(self, uid, account_id):
        return {"leg": copy.deepcopy(self._leg(uid))}

    def _op_account_flat(self, uid, account_id, price=None):
        return {"leg": copy.deepcopy(self._leg(uid))}
