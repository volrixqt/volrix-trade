from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from core.catalog.lots import saved_lot_value
from core.trading.levels import index_option_tick
from core.trading.orders import CASH_SEGMENTS

from ..manager import risk
from .account import LegAccount
from .order import LegOrder
from .states import AMOUNT_DIGITS, CURRENCY_SIGNS, DONE, OPEN_STATES, USD_SEGMENTS, WT
from .values import as_float, lot_number, ms_of, spec_value, symbol_value, usd_key

RULE_FIELDS = ("sl", "target", "trail", "wait", "reentry_sl", "reentry_tg")
REQUEST_FIELDS = (
    "strategy_id",
    "strategy_uid",
    "run_id",
    "strategy_name",
    "leg_id",
    "name",
    "instrument",
    "symbol",
    "display",
    "underlying",
    "segment",
    "option_type",
    "strike",
    "expiry",
    "side",
    "lots",
    "lot_size",
    "tick_size",
    "currency",
    "expiry_at",
    *RULE_FIELDS,
    "squareoff",
    "check",
    "expiry_exit_at_ms",
    "session_exit_at_ms",
    "stop_until_ms",
    "auto_rollover",
    "strike_selection",
    "expiry_spec",
    "init_symbol",
    "remark",
    "tag",
    "execution",
)


@dataclass
class Leg:
    uid: str
    strategy_id: str
    leg_id: str
    instrument: str
    side: str
    lots: int
    lot_size: int | float
    execution: dict[str, Any]
    run_id: str | None = None
    strategy_uid: str = ""
    strategy_name: str | None = None
    cycle: int = 1
    name: str | None = None
    symbol: str | None = None
    display: str | None = None
    underlying: str | None = None
    segment: str | None = None
    option_type: str | None = None
    strike: Any = None
    expiry: str | None = None
    expiry_at: str | None = None
    currency: str = "INR"
    tick_size: float = 0.05
    check: str = "tick"
    sl: dict[str, Any] = field(default_factory=lambda: {"isSL": False})
    target: dict[str, Any] = field(default_factory=lambda: {"isTarget": False})
    trail: dict[str, Any] = field(default_factory=lambda: {"isTrailSL": False})
    wait: dict[str, Any] = field(default_factory=lambda: {"isWT": False})
    reentry_sl: dict[str, Any] = field(default_factory=lambda: {"isReEntry": False})
    reentry_tg: dict[str, Any] = field(default_factory=lambda: {"isReEntry": False})
    squareoff: Any = "this"
    auto_rollover: bool = False
    remark: str = "Entrying Leg"
    tag: str = ""
    expiry_exit_at_ms: int | None = None
    session_exit_at_ms: int | None = None
    stop_until_ms: int | None = None
    stop_armed: bool = True
    no_price_since_ms: int | None = None
    state: str = "NA"
    position: bool = False
    entry_price: float | None = None
    entry_spot: float | None = None
    exit_spot: float | None = None
    strike_selection: Any = None
    expiry_spec: Any = None
    init_symbol: str | None = None
    levels_base: float | None = None
    entry_at: str | None = None
    sl_levels: list[dict[str, Any]] = field(default_factory=list)
    target_levels: list[dict[str, Any]] = field(default_factory=list)
    primary_sl: int | None = None
    trail_ref: float | None = None
    wait_trigger: dict[str, Any] | None = None
    hit_sl: int | None = None
    hit_target: int | None = None
    exit_price: float | None = None
    exit_at: str | None = None
    exit_reason: str | None = None
    exit_remark: str | None = None
    booked_pnl: float = 0.0
    open_lots: int = 0
    reentry_frozen: bool = False
    wait_frozen: bool = False
    ended: bool = False
    accounts: list[LegAccount] = field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None
    archived: bool = False
    version: int = 0
    alerts: set[str] = field(default_factory=set)
    attention_flag: bool = False
    counters: dict[str, int] = field(default_factory=lambda: {"e": 0, "x": 0})
    updated_ms: int = 0
    trail_due: bool = False
    trail_emitted_ms: int = 0
    quiet_note: tuple[str, int] | None = None
    watching: list[tuple[str, str]] = field(default_factory=list)
    sl_cfg: dict[str, Any] | None = field(default=None, repr=False)
    styles: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)

    @property
    def level_tick(self) -> float | None:
        return index_option_tick(self.underlying, self.segment, self.tick_size)

    @property
    def label(self) -> str:
        return self.name or self.display or self.symbol or self.instrument

    @property
    def qty(self) -> int | float:
        value = self.lots * self.lot_size
        return value if isinstance(value, int) else round(value, 10)

    @property
    def digits(self) -> int:
        return AMOUNT_DIGITS.get(self.currency, 2)

    @property
    def gtc(self) -> bool:
        return usd_key(self.instrument)

    def amount(self, value: float) -> str:
        sign = "-" if value < 0 else ""
        return f"{sign}{CURRENCY_SIGNS.get(self.currency, '')}{abs(value):,.{self.digits}f}"

    @property
    def sign(self) -> int:
        return 1 if self.side == "buy" else -1

    @property
    def mode(self) -> str:
        return str(self.execution.get("mode") or "live")

    @property
    def unit(self) -> str:
        segment = self.instrument.split(":")[0]
        if segment in USD_SEGMENTS:
            return "contracts"
        return "shares" if segment in CASH_SEGMENTS else "lots"

    @property
    def perpetual(self) -> bool:
        if not usd_key(self.instrument) or self.instrument.split(":")[0] != "DELTA_FO":
            return False
        return str(self.segment or "").upper() != "OPT" and self.option_type not in ("CE", "PE")

    @property
    def entry_side(self) -> str:
        return "BUY" if self.side == "buy" else "SELL"

    @property
    def exit_side(self) -> str:
        return "SELL" if self.side == "buy" else "BUY"

    @property
    def level_base(self) -> float | None:
        return self.levels_base if self.levels_base is not None else self.entry_price

    @property
    def spot_up(self) -> bool:
        return risk.spot_moves_up_for_profit(self.side, self.symbol, self.segment, self.option_type)

    @property
    def attention(self) -> bool:
        return bool(self.needing())

    @staticmethod
    def told(account: LegAccount) -> str:
        return f"attn:{account.account_id}:{'cancel' if account.stuck_cancels() else 'exit'}"

    def needing(self) -> list[LegAccount]:
        """The accounts here where an exit didn't complete and someone has to act."""
        return [
            account
            for account in self.accounts
            if account.exit_failed
            or account.stuck_cancels()
            or (self.state == DONE and account.held > 0 and not account.busy and not account.limit_wait)
        ]

    @property
    def final(self) -> bool:
        if self.state != DONE:
            return False
        return all(a.held == 0 and not a.busy and not a.exit_failed for a in self.accounts)

    @property
    def phase(self) -> str:
        if self.state == WT:
            return "waiting"
        attention = self.attention
        if self.state != DONE:
            if attention:
                return "attention"
            if any(a.pending_entry > 0 for a in self.accounts):
                return "entering"
            return "open"
        if attention:
            return "attention"
        if not self.final:
            return "exiting"
        if self.exit_reason == "rejected" and not any(a.entered for a in self.accounts):
            return "failed"
        if (
            self.accounts
            and any(a.orders for a in self.accounts)
            and all(a.entered == 0 for a in self.accounts)
        ):
            return "failed"
        return "closed"

    def account(self, account_id: int) -> LegAccount | None:
        for account in self.accounts:
            if account.account_id == account_id:
                return account
        return None

    def order(self, intent_id: str) -> tuple[LegAccount, LegOrder] | None:
        for account in self.accounts:
            for order in account.orders:
                if order.intent_id == intent_id:
                    return account, order
        return None

    def request(self) -> dict[str, Any]:
        return copy.deepcopy({name: getattr(self, name) for name in REQUEST_FIELDS})

    def snapshot(
        self, ltp: tuple[float, int] | None = None, stops_on: dict[int, bool] | None = None
    ) -> dict[str, Any]:
        done = self.state == DONE
        return {
            "uid": self.uid,
            "strategy_id": self.strategy_id,
            "strategy_uid": self.strategy_uid,
            "run_id": self.run_id,
            "strategy_name": self.strategy_name,
            "leg_id": self.leg_id,
            "cycle": self.cycle,
            "name": self.name,
            "instrument": self.instrument,
            "symbol": self.symbol,
            "display": self.display,
            "underlying": self.underlying,
            "segment": self.segment,
            "option_type": self.option_type,
            "strike": self.strike,
            "expiry": self.expiry,
            "expiry_at": self.expiry_at,
            "side": self.side,
            "lots": self.lots,
            "lot_size": self.lot_size,
            "qty": self.qty,
            "tick_size": self.tick_size,
            "currency": self.currency,
            "state": self.state,
            "position": self.position,
            "phase": self.phase,
            "final": self.final,
            "attention": self.attention,
            "mode": self.mode,
            "check": self.check,
            **{name: copy.deepcopy(getattr(self, name)) for name in RULE_FIELDS},
            "squareoff": copy.deepcopy(self.squareoff),
            "auto_rollover": self.auto_rollover,
            "remark": self.remark,
            "tag": self.tag,
            "execution": copy.deepcopy(self.execution),
            "entry_price": self.entry_price,
            "entry_spot": self.entry_spot,
            "exit_spot": self.exit_spot,
            "strike_selection": copy.deepcopy(self.strike_selection),
            "expiry_spec": copy.deepcopy(self.expiry_spec),
            "init_symbol": self.init_symbol,
            "levels_base": self.levels_base,
            "entry_at": self.entry_at,
            "sl_levels": [dict(level) for level in self.sl_levels],
            "target_levels": [dict(level) for level in self.target_levels],
            "primary_sl": self.primary_sl,
            "trail_ref": self.trail_ref,
            "wait_trigger": dict(self.wait_trigger) if self.wait_trigger else None,
            "hit_sl": self.hit_sl,
            "hit_target": self.hit_target,
            "exit_price": self.exit_price,
            "exit_at": self.exit_at,
            "exit_reason": self.exit_reason,
            "exit_remark": self.exit_remark,
            "booked_pnl": self.booked_pnl if self.currency == "INR" else round(self.booked_pnl, self.digits),
            "open_lots": self.open_lots,
            "reentry_frozen": self.reentry_frozen,
            "wait_frozen": self.wait_frozen,
            "ended": self.ended,
            "expiry_exit_at_ms": self.expiry_exit_at_ms,
            "session_exit_at_ms": self.session_exit_at_ms,
            "stop_until_ms": self.stop_until_ms,
            "stop_armed": self.stop_armed,
            "no_price_since_ms": self.no_price_since_ms
            if self.state in OPEN_STATES and self.position
            else None,
            "ltp": ltp[0] if ltp else None,
            "ltp_at_ms": ltp[1] if ltp else None,
            "accounts": [
                a.snapshot(
                    done, self.sign, self.lot_size, bool((stops_on or {}).get(a.account_id)), self.digits
                )
                for a in self.accounts
            ],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "archived": self.archived,
            "version": self.version,
            "alerts": sorted(self.alerts),
        }

    @classmethod
    def from_snapshot(cls, data: dict[str, Any]) -> Leg:
        saved_lot = lot_number(data.get("lot_size"))
        lot_size = saved_lot_value(str(data["instrument"]), data.get("display"), saved_lot)
        leg = cls(
            uid=str(data["uid"]),
            strategy_id=str(data["strategy_id"]),
            leg_id=str(data["leg_id"]),
            instrument=str(data["instrument"]),
            side=str(data["side"]),
            lots=int(data["lots"]),
            lot_size=lot_size,
            execution=copy.deepcopy(data.get("execution") or {}),
        )
        leg.strategy_uid = str(data.get("strategy_uid") or "")
        renamed = risk.LEVELS_FROM_RENAMED.get(leg.execution.get("levels_from"))
        if renamed is not None:
            leg.execution["levels_from"] = renamed
        for name in (
            "run_id",
            "strategy_name",
            "name",
            "symbol",
            "display",
            "underlying",
            "segment",
            "option_type",
            "strike",
            "expiry",
            "expiry_at",
            "check",
            "squareoff",
            "remark",
            "tag",
            "state",
            "entry_at",
            "exit_at",
            "exit_reason",
            "exit_remark",
            "created_at",
            "updated_at",
        ):
            if name in data:
                setattr(leg, name, copy.deepcopy(data[name]))
        for name in RULE_FIELDS:
            if isinstance(data.get(name), dict):
                setattr(leg, name, copy.deepcopy(data[name]))
        leg.cycle = int(data.get("cycle") or 1)
        leg.currency = str(data.get("currency") or "INR").upper()
        leg.tick_size = as_float(data.get("tick_size")) or 0.05
        leg.auto_rollover = bool(data.get("auto_rollover"))
        leg.expiry_exit_at_ms = data.get("expiry_exit_at_ms")
        leg.session_exit_at_ms = data.get("session_exit_at_ms")
        leg.stop_until_ms = data.get("stop_until_ms")
        leg.stop_armed = data.get("stop_armed") is not False
        leg.no_price_since_ms = data.get("no_price_since_ms")
        leg.position = bool(data.get("position"))
        leg.entry_price = as_float(data.get("entry_price"))
        leg.entry_spot = as_float(data.get("entry_spot"))
        leg.exit_spot = as_float(data.get("exit_spot"))
        leg.strike_selection = spec_value(data.get("strike_selection"))
        leg.expiry_spec = spec_value(data.get("expiry_spec"))
        leg.init_symbol = symbol_value(data.get("init_symbol"))
        leg.levels_base = as_float(data.get("levels_base"))
        leg.sl_levels = [dict(level) for level in data.get("sl_levels") or []]
        leg.target_levels = [dict(level) for level in data.get("target_levels") or []]
        leg.primary_sl = data.get("primary_sl")
        leg.trail_ref = as_float(data.get("trail_ref"))
        leg.wait_trigger = dict(data["wait_trigger"]) if data.get("wait_trigger") else None
        leg.hit_sl = data.get("hit_sl")
        leg.hit_target = data.get("hit_target")
        leg.exit_price = as_float(data.get("exit_price"))
        leg.booked_pnl = float(data.get("booked_pnl") or 0.0)
        if lot_size != saved_lot:
            leg.booked_pnl *= lot_size / saved_lot
        leg.open_lots = int(data.get("open_lots") or 0)
        leg.reentry_frozen = bool(data.get("reentry_frozen"))
        leg.wait_frozen = bool(data.get("wait_frozen"))
        leg.ended = bool(data.get("ended"))
        leg.accounts = [LegAccount.from_snapshot(a) for a in data.get("accounts") or []]
        leg.archived = bool(data.get("archived"))
        leg.version = int(data.get("version") or 0)
        leg.alerts = set(data.get("alerts") or [])
        leg.attention_flag = bool(data.get("attention"))
        if leg.attention_flag and not any(key.startswith("attn:") for key in leg.alerts):
            leg.alerts.update(leg.told(account) for account in leg.needing())
        leg.updated_ms = ms_of(leg.updated_at) or 0
        for account in leg.accounts:
            for order in account.orders:
                parts = order.intent_id.split(".")
                if len(parts) == 4 and parts[2][:1] in ("e", "x", "s") and parts[2][1:].isdigit():
                    kind = parts[2][0]
                    leg.counters[kind] = max(leg.counters.get(kind, 0), int(parts[2][1:]))
        return leg
