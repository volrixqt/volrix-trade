from __future__ import annotations

import copy
import datetime as dt
import math

from strategy.sdk.base.support import (
    CONTINUOUS_SUFFIXES,
    calendar_dte,
    contract_dte,
    contract_expiry,
    epoch_ms,
    field,
    is_option_symbol,
    ist_naive,
    json_safe,
    normalize_zero_lots,
    parse_date,
    plain_number,
    positive_number,
    whole,
)
from strategy.sdk.legs.client import EntriesPaused, LegError, LegUnavailable
from strategy.sdk.legs.levels import split_levels

OPEN_STATES = ("AP", "NP")
DEFAULT_STRIKE_SELECTION = {"strikeBy": "moneyness", "strikeVal": 0, "asof": None}
DEFAULT_EXPIRY = {"expType": "weekly", "expNo": 0}
DEFAULT_TARGET = {"isTarget": False, "targetOn": "val", "targetValue": 0}
DEFAULT_SL = {"isSL": False, "SLon": "val", "SLvalue": 0}
DEFAULT_TRAIL = {"isTrailSL": False, "trailSLon": "val", "trailSL_X": 0, "trailSL_Y": 0}
DEFAULT_REENTRY_TG = {"isReEntry": False, "reEntryOn": "asap", "reEntryVal": 0, "reEntryMaxNo": 0}
DEFAULT_REENTRY_SL = {"isReEntry": False, "reEntryOn": "asap", "reEntryVal": 0, "reEntryMaxNo": 0}
DEFAULT_WAIT = {"isWT": False, "wtOn": "val-up", "wtVal": 0, "triggers": []}
EXIT_GRACE = dt.timedelta(seconds=20)
MINUTE = dt.timedelta(minutes=1)
GREEKS = ("iv", "theta", "delta", "gamma", "vega")


class SizeRefused(ValueError):
    pass


def entry_quote(strategy, symbol, candle):
    current = strategy.currentCandle
    if candle is None:
        return strategy.getTimestampData(symbol=symbol, timeframe=1, position="current") or {}
    if candle > current:
        candle = current
    if candle.date() == current.date():
        return strategy.getTimestampData(symbol=symbol, timeframe=1, ts=candle) or {}
    rows = strategy.getCandleData(symbol, endTime=candle, timeframe=1, candleCount=1)
    if rows is None or not len(rows):
        return {}
    if ist_naive(rows["datetime"][-1]).date() != candle.date():
        return {}
    names = rows.columns if hasattr(rows, "columns") else list(rows.keys())
    found = {name: float(str(rows[name][-1])) for name in ("close", *GREEKS) if name in names}
    return {name: value for name, value in found.items() if math.isfinite(value)}


def greeks_known(quote):
    values = [quote.get(name) for name in GREEKS]
    return None not in values and any(values)


WHOLE_LOTS = (
    "A live order trades whole lots of the contract, so it wasn't sent."
)


ROLL_REMARK = "Continuous roll"
SL_TYPES = ("val", "%", "fix", "mtm", "spot_%", "spot_val", "spot_fix")
TRAIL_TYPES = ("val", "%")
WAIT_TYPES = ("val-up", "val-down", "Fixval-up", "Fixval-down", "%val-up", "%val-down")


def _no_reentry():
    return {"isReEntry": False, "reEntryOn": "asap", "reEntryVal": 0, "reEntryMaxNo": 0}


class LegHandler:
    _wait_entry_bar = False
    _expiry_exit_remark = "Exiting option on expiry."

    def __init__(
        self,
        strategy,
        SLonhighLow,
        transactionType,
        optionType,
        qty=None,
        lots=None,
        symbol=None,
        strikeSelection=DEFAULT_STRIKE_SELECTION,
        expiry=DEFAULT_EXPIRY,
        target=DEFAULT_TARGET,
        SL=DEFAULT_SL,
        trailSL=DEFAULT_TRAIL,
        reEntryTg=DEFAULT_REENTRY_TG,
        reEntrySL=DEFAULT_REENTRY_SL,
        waitTrade=DEFAULT_WAIT,
        segment="OPT",
        entryValidity="DAY",
        squareoff="this | all | [1,3,4]",
        remark="Entrying Leg",
        tag="",
        legID=None,
        legName=None,
        autoRollover=False,
        **kwargs,
    ):
        self._strategy = strategy
        nested = kwargs.get("kwargs")
        self.underlying = kwargs.get("underlying") or (
            nested.get("underlying") if isinstance(nested, dict) else None
        )
        self.SLonhighLow = SLonhighLow
        self.transType = transactionType
        self.optionType = optionType
        self.segment = segment
        self._multiplier = None
        self._stock_lot = None
        kind = strategy._kind
        if kind == "mcx":
            self._multiplier = strategy.getLotSize
        qty, lots = normalize_zero_lots(qty, lots)
        if kind == "stock":
            self._stock_lot = self._stock_lot_size(symbol, segment, expiry, qty, lots)
        self.qty, self.lots = self._resolve_quantity(qty, lots)
        self._lots_given = lots is not None or (qty is None and kind != "stock")
        self._setup(
            strikeSelection=strikeSelection,
            expiry=expiry,
            target=target,
            SL=SL,
            trailSL=trailSL,
            reEntryTg=reEntryTg,
            reEntrySL=reEntrySL,
            waitTrade=waitTrade,
            symbol=symbol,
            entryValidity=entryValidity,
            squareoff=squareoff,
            remark=remark,
            tag=tag,
            legID=legID,
            legName=legName,
            autoRollover=autoRollover,
        )
        continuous_of = nested.get("continuous_of") if isinstance(nested, dict) else None
        if continuous_of:
            self._continuous_of = continuous_of
            self._init_symbol = continuous_of

    def _setup(
        self,
        strikeSelection,
        expiry,
        target,
        SL,
        trailSL,
        reEntryTg,
        reEntrySL,
        waitTrade,
        symbol,
        entryValidity,
        squareoff,
        remark,
        tag,
        legID,
        legName,
        autoRollover,
    ):
        self.strikeSelection = strikeSelection
        self.expiry = expiry
        self.target = target
        self.SL = SL
        self.trailSL = trailSL
        self.reEntryTg = reEntryTg
        self.reEntrySL = reEntrySL
        self.waitTrade = waitTrade
        self.high = "high" if self.SLonhighLow else "close"
        self.low = "low" if self.SLonhighLow else "close"
        self.entryValidity = entryValidity
        self._init_symbol = symbol
        self.symbol = symbol
        self.squareoff = squareoff
        self.legID = legID
        self.selectedExp = None
        self.legName = legName
        self.entryRemark = remark
        self.tag = tag
        self.autoRollover = autoRollover
        self._local_state = "NA"
        self._snapshot = None
        self._SLReEntryNo = 0
        self._TgReEntryNo = 0
        self._reentry_frozen = False
        self._wait_frozen = False
        self._adopted = False
        self._expects_wait = False
        self._floor_cycle = 0
        self._continuous_of = None
        self._entryInit_Time = str(self._strategy.currentCandle)
        self._reset_cycle()

    def _reset_cycle(self):
        self._entry_greeks = dict.fromkeys(GREEKS)
        self._entry_SpotPrice = None
        self._entry_StrikePrice = None
        self._entry_Time = None
        self._entry_dte = None
        self._entry_captured = False
        self._rolled_over = False
        self._stopped = False
        self._exit_requested = False
        self._end_sent = False
        self._seen_waiting = False
        self._wait_handled = False
        self._exit_handled = False
        self._position_override = None

    @classmethod
    def _from_snapshot(cls, strategy, snapshot):
        leg = cls.__new__(cls)
        leg._strategy = strategy
        leg.underlying = None
        leg.SLonhighLow = snapshot.get("check", "tick") == "tick"
        leg.transType = snapshot.get("side")
        leg.segment = snapshot.get("segment") or "OPT"
        leg.optionType = snapshot.get("option_type") or ("FUT" if leg.segment == "FUT" else "")
        lot_size = whole(snapshot.get("lot_size")) or 1
        lots = whole(snapshot.get("lots")) or 0
        leg._multiplier = lot_size
        leg._stock_lot = lot_size if strategy._kind == "stock" else None
        leg.qty = lots * lot_size
        leg.lots = lots
        leg._lots_given = True
        reentry_sl = {**_no_reentry(), **(snapshot.get("reentry_sl") or {})}
        reentry_tg = {**_no_reentry(), **(snapshot.get("reentry_tg") or {})}
        for config in (reentry_sl, reentry_tg):
            if config.get("reEntryOn") == "action" and isinstance(config.get("reEntryVal"), str):
                method = getattr(strategy, config["reEntryVal"], None)
                if callable(method):
                    config["reEntryVal"] = method
        selection = snapshot.get("strike_selection")
        spec = snapshot.get("expiry_spec")
        leg._setup(
            strikeSelection=(
                {**DEFAULT_STRIKE_SELECTION, **selection}
                if isinstance(selection, dict)
                else copy.deepcopy(DEFAULT_STRIKE_SELECTION)
            ),
            expiry=(
                dict(spec)
                if isinstance(spec, dict) and spec.get("expType")
                else {"expType": "weekly" if strategy._kind == "index" else "monthly", "expNo": 0}
            ),
            target={**DEFAULT_TARGET, **(snapshot.get("target") or {})},
            SL={**DEFAULT_SL, **(snapshot.get("sl") or {})},
            trailSL={**DEFAULT_TRAIL, **(snapshot.get("trail") or {})},
            reEntryTg=reentry_tg,
            reEntrySL=reentry_sl,
            waitTrade={**DEFAULT_WAIT, "triggers": [], **(snapshot.get("wait") or {})},
            symbol=snapshot.get("symbol"),
            entryValidity="DAY",
            squareoff=snapshot.get("squareoff", "this"),
            remark=snapshot.get("remark") or "",
            tag=snapshot.get("tag") or "",
            legID=snapshot.get("leg_id"),
            legName=snapshot.get("name"),
            autoRollover=bool(snapshot.get("auto_rollover")),
        )
        leg._adopted = True
        if "init_symbol" in snapshot:
            leg._init_symbol = snapshot.get("init_symbol") or None
        if leg.segment == "FUT" and (
            leg._is_continuous(snapshot.get("symbol"))
            or str(snapshot.get("remark") or "").startswith(ROLL_REMARK)
        ):
            leg._continuous_of = snapshot.get("symbol")
        created = ist_naive(snapshot.get("created_at"))
        if created is not None:
            leg._entryInit_Time = str(created)
        leg.selectedExp = parse_date(snapshot.get("expiry"))
        leg._reentry_frozen = bool(snapshot.get("reentry_frozen"))
        leg._wait_frozen = bool(snapshot.get("wait_frozen"))
        leg._update(snapshot)
        leg._wait_handled = True
        leg._exit_handled = snapshot.get("state") == "DONE"
        return leg

    def _stock_lot_size(self, symbol, segment, expiry, qty, lots):
        data = self._strategy._data
        try:
            if symbol:
                if data._getExpiryFromSymbol(symbol) is None:
                    return None
                return data.contract_lot_size(symbol)
            if segment == "FUT":
                return data.contract_lot_size(data.getFutSymbol(expiry.get("expNo", 0)))
            return data.getLotSize()
        except LookupError:
            if lots is not None or qty is None:
                raise
            return None

    def _resolve_quantity(self, qty, lots):
        kind = self._strategy._kind
        qty, lots = normalize_zero_lots(qty, lots)
        if kind == "mcx":
            resolved_lots = lots if lots is not None else (qty / self._multiplier if qty else 1)
            return (lots * self._multiplier if lots else qty or self._multiplier), resolved_lots
        if kind == "stock":
            if lots is not None:
                if self._stock_lot is None:
                    raise LookupError("No verified lot size for this stock contract")
                if not math.isfinite(float(lots)) or lots <= 0 or int(lots) != lots:
                    raise ValueError("Stock lots must be a positive integer")
                qty = lots * self._stock_lot
            elif qty is None and self._stock_lot:
                lots, qty = 1, self._stock_lot
            if qty is None or not math.isfinite(float(qty)) or float(qty) <= 0 or int(qty) != qty:
                raise ValueError("Stock F&O qty must be an explicit positive integer")
            return qty, lots if lots is not None else qty / self._stock_lot if self._stock_lot else None
        lot_size = self._strategy.getLotSize
        qty = qty if not lots else lots * lot_size
        if not qty:
            qty = lot_size
        return qty, lots if lots is not None else (qty / lot_size if lot_size else 1)

    @property
    def _uid(self):
        return self._snapshot.get("uid") if self._snapshot else None

    @property
    def _cycle(self):
        return self._snapshot.get("cycle") if self._snapshot else None

    @property
    def _lot_size(self):
        if self._snapshot and self._snapshot.get("lot_size"):
            return self._snapshot["lot_size"]
        return self._multiplier

    @property
    def multiplier(self):
        return self._multiplier

    @multiplier.setter
    def multiplier(self, value):
        self._multiplier = value

    @property
    def state(self):
        if self._stopped or self._local_state == "DONE":
            return "DONE"
        if self._snapshot is None:
            return self._local_state
        return self._snapshot.get("state") or self._local_state

    @property
    def position(self):
        if self._position_override is not None:
            return self._position_override
        if self._stopped or self._local_state == "DONE" or not self._snapshot:
            return False
        return self._snapshot.get("state") in OPEN_STATES and bool(self._snapshot.get("position", True))

    @position.setter
    def position(self, value):
        self._position_override = bool(value)

    def _update(self, snapshot):
        if not snapshot:
            return False
        current = self._snapshot
        if current is None and (snapshot.get("cycle") or 0) <= self._floor_cycle:
            return False
        if current is not None:
            if snapshot.get("uid") != current.get("uid"):
                if (snapshot.get("cycle") or 0) < (current.get("cycle") or 0):
                    return False
                self._reset_cycle()
                self._expects_wait = False
                self._local_state = "SENT"
            elif (snapshot.get("version") or 0) < (current.get("version") or 0):
                return False
        self._snapshot = snapshot
        if snapshot.get("symbol"):
            self.symbol = snapshot["symbol"]
        if self.selectedExp is None and self.segment != "CASH":
            self.selectedExp = parse_date(snapshot.get("expiry"))
        if self._local_state == "NA":
            self._local_state = "SENT"
        if snapshot.get("state") == "WT" or self._expects_wait:
            self._seen_waiting = True
        if snapshot.get("entry_price") is not None and not self._entry_captured:
            self._capture_entry(snapshot)
        return True

    def _entry_candle(self, entry_at):
        current = self._strategy.currentCandle
        if entry_at is None or current is None:
            return None
        candle = entry_at.replace(second=0, microsecond=0)
        return candle if candle <= current + MINUTE else None

    def _snapshot_greeks(self, snapshot):
        given = snapshot.get("entry_greeks")
        given = given if isinstance(given, dict) else {}
        found = {}
        for name in GREEKS:
            value = given.get(name, snapshot.get(f"entry_{name}"))
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                found[name] = value
        return found

    def _capture_entry(self, snapshot):
        strategy = self._strategy
        current = strategy.currentCandle
        first = self._entry_Time is None
        entry_at = ist_naive(snapshot.get("entry_at"))
        entry_time = entry_at or current
        self._entry_Time = str(entry_time)
        self._entry_dte = contract_dte(strategy._data, self.symbol, entry_time)
        candle = self._entry_candle(entry_at)
        settled = entry_at is None or (candle is not None and candle <= current)
        readable = entry_at is None or candle is not None
        try:
            if self.segment == "OPT":
                given = self._snapshot_greeks(snapshot)
                strike = snapshot.get("strike")
                self._entry_StrikePrice = (
                    float(strike) if strike is not None else self.getStrikeFromSymbol(symbol=self.symbol)
                )
                quote = {}
                if len(given) < len(GREEKS):
                    quote = entry_quote(strategy, self.symbol, candle) if readable else {}
                    settled = settled and (entry_at is None or greeks_known(quote))
                for name in GREEKS:
                    self._entry_greeks[name] = given[name] if name in given else quote.get(name)
            else:
                self._entry_greeks["delta"] = 1
        except Exception as exc:
            settled = settled and entry_at is None
            if first:
                strategy._log(f"Could not read the entry Greeks of leg {self.legID}: {exc}", "warning")
        spot = snapshot.get("entry_spot")
        if spot is None and readable:
            try:
                spot = entry_quote(strategy, strategy.symbolName, candle).get("close")
            except Exception:
                spot = None
        self._entry_SpotPrice = spot
        self._entry_captured = settled and (entry_at is None or spot is not None)

    def getExpFromSymbol(self, symbol):
        kind = self._strategy._kind
        if kind == "stock":
            return self._strategy._data._getExpiryFromSymbol(symbol)
        is_future = kind != "mcx" and isinstance(symbol, str) and symbol.endswith("FUT")
        if is_option_symbol(symbol) or is_future:
            name = self._strategy.underlyingName
            try:
                return dt.datetime.strptime(symbol[len(name) : len(name) + 7], "%d%b%y").date()
            except (TypeError, ValueError):
                return None
        return None

    def getStrikeFromSymbol(self, symbol):
        if is_option_symbol(symbol):
            name = self._strategy.underlyingName
            return float(symbol[len(name) + 7 : -2])
        return None

    def __getSymbol(self):
        strategy = self._strategy
        kind = strategy._kind
        if kind == "stock" and self.symbol is None:
            if self.segment == "OPT" and self.strikeSelection["strikeBy"] == "strike":
                self.selectedExp = strategy.getExpiry(**self.expiry)
                return strategy.getOptSymbol(
                    {"by": "strike", "at": self.strikeSelection["strikeVal"]}, self.expiry, self.optionType
                )
            if self.segment == "FUT":
                self.selectedExp = strategy._data.future_expiry(self.expiry["expNo"])
                return strategy._data.getFutSymbol(self.expiry["expNo"])
        if self.symbol is None:
            if self.segment == "FUT":
                if kind == "mcx":
                    future = strategy._data.getFutSymbol(expNo=self.expiry["expNo"])
                    if "-" not in future:
                        self.selectedExp = strategy.getExpiry(**self.expiry)
                    return future
                self.expiry = {**self.expiry, "expType": "monthly"}
                future = strategy._data.getFutSymbol(expNo=self.expiry["expNo"])
                self.selectedExp = self.getExpFromSymbol(future)
                if self.selectedExp is None:
                    self.selectedExp = strategy.getExpiry(**self.expiry)
                return future
            if self.segment == "OPT":
                by = self.strikeSelection["strikeBy"]
                if by in ("moneyness", "strike", "moneyness fut") and not (kind == "stock" and by == "strike"):
                    value = self.strikeSelection["strikeVal"]
                    if type(value) is int:
                        self.strikeSelection["strikeVal"] = (
                            "atm" if value == 0 else f"otm{abs(value)}" if value < 0 else f"itm{abs(value)}"
                        )
                self.selectedExp = strategy.getExpiry(**self.expiry)
                return strategy.getOptSymbol(
                    {
                        "by": self.strikeSelection["strikeBy"],
                        "at": self.strikeSelection["strikeVal"],
                        "roundoff": self.strikeSelection.get("roundoff"),
                    },
                    exp=self.expiry,
                    opType=self.optionType,
                    asof=self.strikeSelection.get("asof"),
                )
            if self.segment == "CASH":
                return strategy.symbolName
            return None
        self.selectedExp = self.getExpFromSymbol(self.symbol)
        if self.segment == "FUT" and kind != "mcx":
            self.expiry = {**self.expiry, "expType": "monthly"}
        return self.symbol

    def _expiry_cutoff(self, day):
        return self._strategy._expiry_exit_candle(day)

    def _past_cutoff(self):
        expiry = self.selectedExp
        if expiry is None:
            return False
        today = self._strategy.currentDay
        if today > expiry:
            return True
        if today == expiry:
            cutoff = self._expiry_cutoff(expiry)
            return cutoff is not None and self._strategy.currentCandle >= cutoff
        return False

    def _order_lots(self, lot_size):
        name = self.legName or self.legID
        if self._lots_given and self._strategy._kind != "stock":
            lots = whole(self.lots)
            if not lots or lots <= 0:
                raise SizeRefused(f"Leg {name}: lots must be a whole number, not {self.lots}. {WHOLE_LOTS}")
            self.qty = lots * lot_size
            return lots
        lots = whole(self.qty / lot_size) if lot_size else None
        if not lots or lots <= 0:
            raise SizeRefused(
                f"Leg {name}: qty {self.qty} isn't a multiple of the lot size {lot_size} of {self.symbol}. "
                f"{WHOLE_LOTS}"
            )
        return lots

    def _known_levels(self, rule, flag, many, on, value, label):
        if not isinstance(rule, dict) or not rule.get(flag):
            return rule
        configs = rule.get(many) or (
            [{on: rule.get(on), value: rule.get(value)}]
            if rule.get(on) and rule.get(value) is not None
            else []
        )
        kept = [config for config in configs if isinstance(config, dict) and config.get(on) in SL_TYPES]
        if len(kept) == len(configs):
            return rule
        dropped = ", ".join(repr(c.get(on) if isinstance(c, dict) else c) for c in configs if c not in kept)
        self._strategy._log(
            f"Leg {self.legName or self.legID}: {on} {dropped} isn't a {label} type ({', '.join(SL_TYPES)}), so "
            f"the leg enters without that {label}.",
            "warning",
        )
        return {flag: True, many: kept} if kept else {flag: False}

    def _known_trail(self):
        trail = self.trailSL
        if not isinstance(trail, dict) or not trail.get("isTrailSL") or trail.get("trailSLon") in TRAIL_TYPES:
            return trail
        self._strategy._log(
            f"Leg {self.legName or self.legID}: trailSLon {trail.get('trailSLon')!r} isn't val or %, so the leg "
            "doesn't trail its stop-loss.",
            "warning",
        )
        return {**trail, "isTrailSL": False, "trailSLon": "val"}

    def _size_args(self):
        if self._lots_given:
            return {"qty": None, "lots": self.lots}
        return {"qty": self.qty, "lots": None}

    def _squareoff_field(self):
        if self.squareoff == "all":
            return "all"
        if isinstance(self.squareoff, (list, tuple)):
            return [str(item) for item in self.squareoff]
        return "this"

    def _add_request(self):
        strategy = self._strategy
        data = strategy._data
        record = data.resolve(self.symbol)
        lot_size = whole(field(record, "lot_size")) or 1
        lots = self._order_lots(lot_size)
        expiry = parse_date(field(record, "expiry"))
        if self.segment != "CASH":
            if self.selectedExp is None and expiry is not None:
                self.selectedExp = expiry
            expiry = expiry or self.selectedExp
        else:
            expiry = None
        option_type = None
        if is_option_symbol(self.symbol):
            option_type = self.symbol[-2:]
        elif self.segment == "OPT":
            option_type = self.optionType
        expiry_exit = self._expiry_cutoff(expiry) if expiry is not None else None
        session_exit = strategy._session_exit(self.segment)
        return {
            "strategy_id": strategy._strategy_id,
            "run_id": strategy._run_id,
            "strategy_name": strategy._strategy_name,
            "leg_id": self.legID,
            "name": self.legName,
            "instrument": field(record, "key"),
            "symbol": self.symbol,
            "display": field(record, "display_name") or self.symbol,
            "underlying": getattr(data, "underlying_key", None),
            "segment": self.segment,
            "option_type": option_type,
            "strike": plain_number(field(record, "strike")),
            "expiry": expiry.isoformat() if expiry else None,
            "side": str(self.transType).lower(),
            "lots": lots,
            "lot_size": lot_size,
            "tick_size": plain_number(field(record, "tick_size")),
            "sl": json_safe(self._known_levels(self.SL, "isSL", "SLs", "SLon", "SLvalue", "stop-loss")),
            "target": json_safe(
                self._known_levels(self.target, "isTarget", "targets", "targetOn", "targetValue", "target")
            ),
            "trail": json_safe(self._known_trail()),
            "wait": json_safe(self.waitTrade),
            "reentry_sl": json_safe(self.reEntrySL),
            "reentry_tg": json_safe(self.reEntryTg),
            "squareoff": self._squareoff_field(),
            "check": "tick" if self.SLonhighLow else "close",
            "expiry_exit_at_ms": epoch_ms(expiry_exit + MINUTE + EXIT_GRACE) if expiry_exit else None,
            "session_exit_at_ms": epoch_ms(session_exit + EXIT_GRACE) if session_exit else None,
            "stop_until_ms": strategy._stop_until_ms(),
            "auto_rollover": bool(self.autoRollover),
            **self._replay_fields(),
            "remark": strategy._trim_remark(self.entryRemark),
            "tag": strategy._trim_order_tag(self.tag),
            "execution": strategy._execution_block(self.segment),
        }

    def _replay_fields(self):
        return {
            "strike_selection": json_safe(self.strikeSelection) if isinstance(self.strikeSelection, dict) else None,
            "expiry_spec": json_safe(self.expiry) if isinstance(self.expiry, dict) else None,
            "init_symbol": self._init_symbol if isinstance(self._init_symbol, str) else None,
        }

    def _is_continuous(self, symbol):
        if not symbol:
            return False
        text = str(symbol).upper()
        if text.endswith(CONTINUOUS_SUFFIXES):
            return True
        return self._strategy._kind == "mcx" and text == str(self._strategy.symbolName).upper()

    def initLeg(self):
        if self._local_state != "NA" or self._snapshot is not None or self.__dict__.get("_queued"):
            return
        strategy = self._strategy
        self.symbol = self.__getSymbol()
        if self.segment == "FUT" and self._continuous_of is None and self._is_continuous(self.symbol):
            self._continuous_of = self.symbol
        if not self.symbol:
            strategy._log(f"GOT NONE symbol for {strategy.currentCandle}", "warning")
            self._local_state = "DONE"
            return
        if self._past_cutoff():
            self._local_state = "DONE"
            return
        if self.waitTrade.get("isWT") and self.waitTrade.get("wtOn") not in WAIT_TYPES:
            strategy._log(
                f"Leg {self.legName or self.legID}: wtOn {self.waitTrade.get('wtOn')!r} isn't one of "
                f"{', '.join(WAIT_TYPES)}. The wait trade never triggers on it, so the leg isn't entered.",
                "warning",
            )
            self._local_state = "DONE"
            return
        try:
            request = self._add_request()
        except SizeRefused as exc:
            strategy._log(str(exc), "error")
            self._local_state = "DONE"
            return
        self._expects_wait = bool(self.waitTrade.get("isWT"))
        self._queued = True
        strategy._queue_leg(request, self._added)

    def _added(self, outcome):
        self._queued = False
        strategy = self._strategy
        name = self.legName or self.legID
        if isinstance(outcome, EntriesPaused):
            strategy._log(f"New entries are paused: leg {name} was not entered.", "warning")
            self._local_state = "DONE"
            return
        if isinstance(outcome, LegUnavailable):
            strategy._log(f"Leg {name} not sent ({outcome}); trying again next minute.", "error")
            return
        if isinstance(outcome, LegError):
            if str(outcome).startswith("No live price"):
                strategy._log(f"Leg {name}: {outcome} Trying again next minute.", "warning")
                return
            strategy._log(f"Leg {name} was refused: {outcome}", "error")
            self._local_state = "DONE"
            return
        strategy._receive(outcome.get("leg"), leg=self)
        if self.state == "WT":
            strategy._triggers.append(self.legID)

    def _settle(self):
        if self.__dict__.get("_queued"):
            self._strategy._flush_legs()

    def _send(self, op, **fields):
        reply = self._strategy._leg_call(op, uid=self._uid, **fields)
        self._strategy._receive(reply.get("leg"), leg=self)
        return reply

    def _remote_exit(self, remark):
        try:
            self._send("exit", remark=self._strategy._trim_remark(remark), reason="strategy")
        except LegUnavailable:
            raise
        except LegError as exc:
            self._strategy.log(f"Exit of leg {self.legName or self.legID} not sent: {exc}", "warning")
        return True

    def placeorder(
        self, price=None, action="entry", remark="", candle="current", isWTEntry=False, qty=None, lots=None
    ):
        if action == "exit":
            self.exitTrade(price=price, remark=remark)
            return None
        if action == "partial_exit":
            return self.partialExit(qty=qty, lots=lots, price=price, remark=remark)
        if action != "entry":
            return False
        if self._local_state == "NA" and self._snapshot is None:
            self.initLeg()
            self._settle()
            return None if self.is_open or self.is_WT else False
        if self.state == "WT" and not self._stopped:
            self._remote_exit(remark or "Wait trade entered now")
            self._mark_stopped()
            leg_id = self._strategy.addLeg(
                transactionType=self.transType,
                optionType=self.optionType,
                **self._size_args(),
                symbol=self.symbol,
                strikeSelection=self.strikeSelection,
                expiry=self.expiry,
                target=self.target,
                SL=self.SL,
                trailSL=self.trailSL,
                reEntrySL=self.reEntrySL,
                reEntryTg=self.reEntryTg,
                waitTrade={"isWT": False, "wtOn": "val-up", "wtVal": 0, "triggers": []},
                segment=self.segment,
                entryValidity=self.entryValidity,
                squareoff=self.squareoff,
                remark=remark or self.entryRemark,
                tag=self.tag,
                legID=self.legID,
                legName=self.legName,
                autoRollover=self.autoRollover,
            )
            entered = self._strategy.LEG(leg_id) if leg_id else None
            if entered is not None:
                entered._settle()
            return None if entered is not None and entered.is_open else False
        self._strategy.log(
            f"Leg {self.legName or self.legID} is {self.state}: placeorder(action='entry') enters only a leg "
            "that hasn't entered yet or is waiting.",
            "warning",
        )
        return False

    def _partial_exit_size(self, qty, lots):
        if (qty is None) == (lots is None):
            raise ValueError("partialExit needs exactly one of qty or lots")
        if not positive_number(qty if lots is None else lots):
            raise ValueError("partialExit qty/lots must be a finite positive number")
        return self._resolve_quantity(qty, lots)

    def _owned_open_qty(self):
        snapshot = self._snapshot
        if not snapshot or snapshot.get("state") not in OPEN_STATES:
            return 0
        open_lots = snapshot.get("open_lots")
        if open_lots is None:
            open_lots = snapshot.get("lots") or 0
        return open_lots * (snapshot.get("lot_size") or 1)

    def partialExit(self, qty=None, lots=None, price=None, remark="Partial exit"):
        qty, lots = self._partial_exit_size(qty, lots)
        self._strategy._note_price("partialExit", price)
        self._settle()
        if not (self.position and self.is_open):
            return False
        remaining = self._owned_open_qty()
        if remaining <= 0:
            return False
        if qty >= remaining:
            self.exitTrade(price=price, remark=remark)
            return not self.position
        lot_size = self._snapshot.get("lot_size") or 1
        close_lots = whole(qty / lot_size)
        if not close_lots:
            self._strategy._log(
                f"A partial exit of {qty} from leg {self.legName or self.legID} isn't a whole number of lots "
                f"(lot size {lot_size}). {WHOLE_LOTS}",
                "error",
            )
            return False
        uid = self._uid
        self._strategy._partial_remarks[uid] = self._strategy._trim_remark(remark)
        try:
            self._send("partial_exit", lots=close_lots, remark=self._strategy._trim_remark(remark))
        except LegUnavailable:
            self._strategy._partial_remarks.pop(uid, None)
            raise
        except LegError as exc:
            self._strategy._partial_remarks.pop(uid, None)
            self._strategy.log(f"Partial exit of leg {self.legName or self.legID} not sent: {exc}", "warning")
            return False
        return True

    def partial_exit(self, quantity=None, lots=None, price=None, remark="Partial exit"):
        return self.partialExit(qty=quantity, lots=lots, price=price, remark=remark)

    def waitTradeEntry(self):
        return self.is_WT

    def _frozen(self, name):
        local = self._reentry_frozen if name == "reentry_frozen" else self._wait_frozen
        return local or bool((self._snapshot or {}).get(name))

    def waitTradeCheck(self, newday=False):
        if self._frozen("wait_frozen") and self.state == "WT":
            self.stop  # noqa: B018

    def checkSL(self, cp, newday=False):
        return None

    def checkTarget(self, cp, newday=False):
        return None

    def checktrailSL(self, cp, newday=False):
        return None

    def checkAP(self, newday=False):
        if self.position:
            self._strategy._sync_position_extremes(symbol=self.symbol)

    def modifySLTG(self, toModify="SL", value=None, index=0, resetTrailRef=True):
        self._settle()
        if not self.position or value is None:
            return None
        try:
            reply = self._send(
                "modify",
                what=toModify,
                value=float(value),
                index=int(index),
                reset_trail=bool(resetTrailRef),
                force=False,
            )
        except LegUnavailable:
            raise
        except LegError as exc:
            self._strategy.log(
                f"Modify {toModify} of leg {self.legName or self.legID} refused: {exc}", "warning"
            )
            return None
        if reply.get("refused"):
            self._strategy.log(f"Modify {toModify} of leg {self.legName or self.legID}: {reply['refused']}")
        return None

    def modifyTrailRef(self, val):
        self._settle()
        if not self.position:
            return None
        try:
            self._send("trail_ref", value=float(val))
        except LegUnavailable:
            raise
        except LegError as exc:
            self._strategy.log(
                f"Trail reference of leg {self.legName or self.legID} refused: {exc}", "warning"
            )
        return None

    def reEntry(self, isSL=True, price=None):
        self._local_state = "DONE"
        if self._frozen("reentry_frozen"):
            return
        strategy = self._strategy
        tag = "SL" if isSL else "TG"
        if isSL:
            reEntrySL = self.reEntrySL
            reEntrySL["reEntryMaxNo"] -= 1
            reEntryTg = self.reEntryTg
        else:
            reEntryTg = self.reEntryTg
            reEntryTg["reEntryMaxNo"] -= 1
            reEntrySL = self.reEntrySL
        config = self.reEntrySL if isSL else self.reEntryTg
        mode = config["reEntryOn"]
        entry_price = self.entry_price
        reverse = "buy" if self.transType == "sell" else "sell"
        common = dict(
            **self._size_args(),
            optionType=self.optionType,
            segment=self.segment,
            strikeSelection=self.strikeSelection,
            expiry=self.expiry,
            target=self.target,
            SL=self.SL,
            trailSL=self.trailSL,
            reEntrySL=reEntrySL,
            reEntryTg=reEntryTg,
            tag=self.tag,
            legID=self.legID,
            legName=self.legName,
            squareoff=self.squareoff,
            autoRollover=self.autoRollover,
        )
        if mode == "asap":
            strategy._triggers.append(
                lambda: strategy.addLeg(
                    transactionType=self.transType,
                    symbol=self._init_symbol,
                    waitTrade={"isWT": False, "wtOn": "val-up", "wtVal": 0},
                    remark=f"ReEntry {tag} | ASAP",
                    **common,
                )
            )
        if mode == "asap-rev":
            strategy._triggers.append(
                lambda: strategy.addLeg(
                    transactionType=reverse,
                    symbol=self._init_symbol,
                    waitTrade={"isWT": False, "wtOn": "val-up", "wtVal": 0},
                    remark=f"ReEntry {tag} | ASAP REV",
                    **common,
                )
            )
        elif mode in ("cost", "cost-rev"):
            if price is None:
                price = self.current_close
            wait_on = "Fixval-up" if price < entry_price else "Fixval-down"
            side = self.transType if mode == "cost" else reverse
            label = "COST" if mode == "cost" else "COST REV"
            strategy._triggers.append(
                lambda: strategy.addLeg(
                    transactionType=side,
                    symbol=self.symbol,
                    waitTrade={"isWT": True, "wtOn": wait_on, "wtVal": entry_price},
                    remark=f"ReEntry {tag} | {label}",
                    **common,
                )
            )
        elif mode in ("withWT", "withWT-rev"):
            side = self.transType if mode == "withWT" else reverse
            label = "ASAP WT" if mode == "withWT" else "ASAP REV WT"
            strategy._triggers.append(
                lambda: strategy.addLeg(
                    transactionType=side,
                    symbol=self._init_symbol,
                    waitTrade=self.waitTrade,
                    remark=f"ReEntry {tag} | {label}",
                    **common,
                )
            )
        elif mode == "newLeg":
            for leg in config["reEntryVal"]:
                if "side" in leg:
                    strategy._triggers.append(lambda _leg=leg: strategy.add_managed_leg(**_leg))
                else:
                    strategy._triggers.append(lambda _leg=leg: strategy.addLeg(**_leg))
        elif mode == "action":
            args = () if not config.get("reEntryValargs") else config["reEntryValargs"]
            action = config["reEntryVal"]
            if callable(action):
                strategy._triggers.append(lambda: action(*args))
            else:
                strategy._log(
                    f"Leg {self.legName or self.legID}: re-entry action {action!r} isn't callable.", "error"
                )

    def rollover(
        self, strikeSelection=None, SL=None, target=None, reEntrySL=None, reEntryTg=None, waitTrade=None
    ):
        self._settle()
        if not self.position or self._rolled_over:
            return False
        strategy = self._strategy
        new_expiry = {
            "expType": self.expiry.get("expType", "weekly"),
            "expNo": self.expiry.get("expNo", 0) + 1,
        }
        if self.segment == "FUT":
            future_expiry = getattr(strategy._data, "future_expiry", None)
            next_rank = None
            for rank in range(3):
                try:
                    candidate = (
                        future_expiry(rank)
                        if callable(future_expiry)
                        else strategy.getExpiry("monthly", rank)
                    )
                except (LookupError, ValueError):
                    break
                if candidate and self.selectedExp and candidate > self.selectedExp:
                    next_rank = rank
                    break
            if next_rank is None:
                if self.selectedExp is not None and strategy.currentDay >= self.selectedExp:
                    self.exitTrade(remark="No next monthly future available on expiry.")
                return False
            new_expiry = {"expType": "monthly", "expNo": next_rank}
        self.exitTrade(remark="Rollover - Squaring off current position")
        if self.position:
            return False
        new_strike = strikeSelection if strikeSelection is not None else self.strikeSelection
        new_sl = SL if SL is not None else self.SL
        new_target = target if target is not None else self.target
        new_reentry_sl = reEntrySL if reEntrySL is not None else _no_reentry()
        new_reentry_tg = reEntryTg if reEntryTg is not None else _no_reentry()
        new_wait = (
            waitTrade
            if waitTrade is not None
            else {"isWT": False, "wtOn": "val-up", "wtVal": 0, "triggers": []}
        )
        symbol = None if self.segment == "FUT" else self._init_symbol
        size = self._size_args()
        strategy._triggers.append(
            lambda: strategy.addLeg(
                transactionType=self.transType,
                optionType=self.optionType,
                **size,
                symbol=symbol,
                strikeSelection=new_strike,
                expiry=new_expiry,
                target=new_target,
                SL=new_sl,
                trailSL=self.trailSL,
                reEntrySL=new_reentry_sl,
                reEntryTg=new_reentry_tg,
                waitTrade=new_wait,
                segment=self.segment,
                entryValidity=self.entryValidity,
                squareoff=self.squareoff,
                remark=f"Rollover Entry | {self.entryRemark}",
                tag=self.tag,
                legID=self.legID,
                legName=self.legName,
                autoRollover=self.autoRollover,
            )
        )
        self._rolled_over = True
        return True

    def _next_future(self):
        data = self._strategy._data
        for rank in range(3):
            try:
                expiry = data.future_expiry(rank)
            except (LookupError, ValueError):
                return None
            if expiry and self.selectedExp and expiry > self.selectedExp:
                ranked = getattr(data, "_ranked_future", None)
                found = ranked(data._root, rank) if callable(ranked) else None
                symbol = data.symbol_for(found.key) if found is not None else None
                return symbol or data.getFutSymbol(rank), rank
        return None

    def _held_levels(self):
        snapshot = self._snapshot or {}
        sl = self.SL
        if self.SL.get("isSL") and snapshot.get("sl_levels"):
            sl = {
                "isSL": True,
                "SLs": [
                    {"SLon": "spot_val" if level.get("isSpot") else "fix", "SLvalue": level["value"]}
                    for level in snapshot["sl_levels"]
                    if level.get("value") is not None
                ],
            }
        target = self.target
        if self.target.get("isTarget") and snapshot.get("target_levels"):
            target = {
                "isTarget": True,
                "targets": [
                    {"targetOn": "spot_val" if level.get("isSpot") else "fix", "targetValue": level["value"]}
                    for level in snapshot["target_levels"]
                    if level.get("value") is not None
                ],
            }
        return sl, target

    def _roll_continuous(self):
        strategy = self._strategy
        name = self.legName or self.legID
        following = self._next_future()
        if following is None:
            strategy._log(
                f"Leg {name} on {self._continuous_of}: no next contract to roll to, so it exits at expiry.",
                "warning",
            )
            self.exitTrade(remark=self._expiry_exit_remark)
            return False
        symbol, rank = following
        sl, target = self._held_levels()
        config = dict(
            transactionType=self.transType,
            optionType=self.optionType,
            **self._size_args(),
            symbol=symbol,
            expiry={"expType": "monthly", "expNo": rank},
            target=target,
            SL=sl,
            trailSL=self.trailSL,
            reEntrySL=self.reEntrySL,
            reEntryTg=self.reEntryTg,
            waitTrade={"isWT": False, "wtOn": "val-up", "wtVal": 0, "triggers": []},
            segment="FUT",
            entryValidity=self.entryValidity,
            squareoff=self.squareoff,
            remark=f"{ROLL_REMARK} | {self.entryRemark}",
            tag=self.tag,
            legID=self.legID,
            legName=self.legName,
            autoRollover=self.autoRollover,
            continuous_of=self._continuous_of,
        )
        strategy._log(
            f"Leg {name} holds {self._continuous_of}: its contract "
            f"{self.symbol} expires today, so it is rolled to {symbol} with the same stop-loss and target "
            "levels (an exit and a new entry at the market)."
        )
        self.exitTrade(remark=f"{ROLL_REMARK} - squaring off the expiring contract")
        if self.position:
            return False
        strategy._triggers.append(lambda: strategy.addLeg(**config))
        self._rolled_over = True
        return True

    def stop_reentry(self, freeze_wait_trade=True, cancel_wait_trade=True):
        self._settle()
        was_waiting = self.state == "WT"
        self._reentry_frozen = True
        if freeze_wait_trade:
            self._wait_frozen = True
        if self._snapshot is not None and self.state != "DONE":
            try:
                self._send(
                    "stop_reentry", freeze_wait=bool(freeze_wait_trade), cancel_wait=bool(cancel_wait_trade)
                )
            except LegUnavailable:
                raise
            except LegError as exc:
                self._strategy.log(f"Stop re-entry of leg {self.legName or self.legID}: {exc}", "warning")
        if freeze_wait_trade and cancel_wait_trade and was_waiting:
            self.stop  # noqa: B018
        return True

    def _remote_end(self):
        snapshot = self._snapshot
        if snapshot is None or snapshot.get("state") != "DONE" or snapshot.get("ended") or self._end_sent:
            return
        self._end_sent = True
        try:
            self._send("end")
        except LegUnavailable:
            raise
        except LegError as exc:
            self._strategy.log(f"Leg {self.legName or self.legID} not marked as ended: {exc}", "warning")

    def exitTrade(self, price=None, remark="square off req"):
        self._strategy._note_price("exitTrade", price)
        self._settle()
        self._exit_requested = True
        snapshot = self._snapshot
        if snapshot is not None:
            state = snapshot.get("state")
            if not self._stopped and (state == "WT" or (state in OPEN_STATES and self.position)):
                self._remote_exit(remark)
            elif not self._stopped:
                self._remote_end()
        self._local_state = "DONE"
        self._drop_trigger()

    def _drop_trigger(self):
        triggers = self._strategy._triggers
        if self.legID in triggers:
            triggers.remove(self.legID)

    def trailSLtoCost(self):
        return None

    def squareoffAll(self):
        legs = list(self._strategy._Legs.values())
        for leg in legs:
            leg.stop_reentry()
        self._strategy.turnoffTriggers  # noqa: B018
        for leg in legs:
            leg.exitTrade()

    def squareoffRelated(self, legs):
        for leg in legs:
            if leg in self._strategy._Legs:
                self._strategy._Legs[leg].exitTrade()

    def _freeze_locally(self):
        self._reentry_frozen = True
        self._wait_frozen = True

    def _mark_stopped(self):
        self._exit_requested = True
        self._stopped = True
        self._local_state = "DONE"
        self._drop_trigger()

    @property
    def stop(self):
        self._settle()
        snapshot = self._snapshot
        if snapshot is not None and snapshot.get("state") == "WT" and not self._stopped:
            self._remote_exit("Wait cancelled")
        elif (
            snapshot is not None
            and snapshot.get("state") in OPEN_STATES
            and self.position
            and not self._stopped
        ):
            self._release()
        self._mark_stopped()

    def _release(self):
        try:
            self._send(
                "set_risk",
                sl={"isSL": False},
                target={"isTarget": False},
                trail={"isTrailSL": False, "trailSLon": "val", "trailSL_X": 0, "trailSL_Y": 0},
            )
            self._send("stop_reentry", freeze_wait=True, cancel_wait=False)
        except LegUnavailable:
            raise
        except LegError as exc:
            self._strategy.log(
                f"Leg {self.legName or self.legID}: its stop-loss and target stay: {exc}", "warning"
            )
            return
        self._strategy.log(
            f"Leg {self.legName or self.legID}: stop leaves its open position without a stop-loss, target or "
            "re-entry. It is still closed by squareoff_all, the intraday cutoff and the "
            "expiry exit.",
            "warning",
        )

    def runLeg(self, newday=False):
        strategy = self._strategy
        if self._local_state == "NA" and self._snapshot is None and not self._stopped:
            self.initLeg()
        snapshot = self._snapshot
        if snapshot is not None:
            entered = snapshot.get("entry_price") is not None
            if self._seen_waiting and not self._wait_handled and entered:
                self._wait_handled = True
                self._drop_trigger()
                if not self._stopped and not self._frozen("wait_frozen"):
                    for leg in self.waitTrade.get("triggers") or []:
                        strategy._triggers.append(lambda _leg=leg: strategy.addLeg(**_leg))
            if snapshot.get("state") == "DONE" and not self._exit_handled:
                self._exit_handled = True
                self._after_exit(snapshot)
                return
        if self.state == "DONE":
            return
        if self.selectedExp is not None and self._past_cutoff():
            if self._continuous_of and self.position and not self._rolled_over:
                self._roll_continuous()
            elif self.autoRollover and self.position and not self._rolled_over:
                self.rollover()
            else:
                self.exitTrade(remark=self._expiry_exit_remark)
            return
        if self.state == "WT":
            self.waitTradeCheck(newday=newday)
        elif self.state in OPEN_STATES and self.position:
            strategy._sync_position_extremes(symbol=self.symbol)

    def _after_exit(self, snapshot):
        self._drop_trigger()
        reason = snapshot.get("exit_reason")
        if self._exit_requested or self._stopped or reason not in ("sl", "target"):
            return
        strategy = self._strategy
        if self.squareoff == "all":
            for leg in list(strategy._Legs.values()):
                leg._freeze_locally()
            strategy._Strategy__inputTrigger = False
            strategy._triggers = []
            self._local_state = "DONE"
            return
        is_sl = reason == "sl"
        config = self.reEntrySL if is_sl else self.reEntryTg
        frozen = self._frozen("reentry_frozen")
        if not frozen and config.get("isReEntry") and config.get("reEntryMaxNo", 0) > 0:
            if is_sl:
                self._SLReEntryNo += 1
            else:
                self._TgReEntryNo += 1
            self.reEntry(isSL=is_sl, price=snapshot.get("exit_price"))
        else:
            self._local_state = "DONE"

    @property
    def entry_price(self):
        if not self._snapshot or self._snapshot.get("entry_price") is None:
            return 0
        return self._snapshot["entry_price"]

    def _quote(self):
        return self._strategy.getTimestampData(symbol=self.symbol, position="current", timeframe=1)

    @property
    def current_close(self):
        quote = self._quote()
        if not quote:
            return 0
        return quote["close"]

    def _entry_greek(self, name):
        if self.segment != "OPT":
            return None
        value = self._entry_greeks.get(name)
        return 0 if not value else value

    def _current_greek(self, name):
        if self.segment != "OPT":
            return None
        quote = self._quote()
        if not quote:
            return 0
        return quote.get(name)

    @property
    def entry_iv(self):
        return self._entry_greek("iv")

    @property
    def current_iv(self):
        return self._current_greek("iv")

    @property
    def entry_theta(self):
        return self._entry_greek("theta")

    @property
    def current_theta(self):
        return self._current_greek("theta")

    @property
    def entry_delta(self):
        return self._entry_greek("delta")

    @property
    def current_delta(self):
        return self._current_greek("delta")

    @property
    def entry_gamma(self):
        return self._entry_greek("gamma")

    @property
    def current_gamma(self):
        return self._current_greek("gamma")

    @property
    def entry_vega(self):
        return self._entry_greek("vega")

    @property
    def current_vega(self):
        return self._current_greek("vega")

    @property
    def entry_SpotPrice(self):
        return self._entry_SpotPrice

    @property
    def entry_StrikePrice(self):
        return self._entry_StrikePrice

    @property
    def hit_SL_type(self):
        snapshot = self._snapshot or {}
        index = snapshot.get("hit_sl")
        levels = snapshot.get("sl_levels") or []
        if index is not None and index < len(levels):
            return levels[index]["type"]
        return None

    @property
    def hit_target_type(self):
        snapshot = self._snapshot or {}
        index = snapshot.get("hit_target")
        levels = snapshot.get("target_levels") or []
        if index is not None and index < len(levels):
            return levels[index]["type"]
        return None

    @staticmethod
    def _minutes_since(text, now):
        if text is None:
            raise ValueError("This leg hasn't entered yet.")
        return round((now - dt.datetime.fromisoformat(text)).total_seconds() / 60)

    @property
    def minutes_post_entry(self):
        return self._minutes_since(self._entry_Time, self._strategy.currentCandle)

    @property
    def minutes_post_initiation(self):
        return self._minutes_since(self._entryInit_Time, self._strategy.currentCandle)

    @property
    def entry_DTE(self):
        return self._entry_dte

    @property
    def DTE(self):
        return contract_dte(self._strategy._data, self.symbol, self._strategy.currentCandle)

    @property
    def entry_calendar_DTE(self):
        if self._entry_Time is None:
            return None
        return calendar_dte(contract_expiry(self.symbol), dt.datetime.fromisoformat(self._entry_Time))

    @property
    def calendar_DTE(self):
        return calendar_dte(contract_expiry(self.symbol), self._strategy.currentCandle)

    @property
    def is_open(self):
        return self.state in OPEN_STATES

    @property
    def is_WT(self):
        return self.state == "WT"

    def data(self):
        start = (self._strategy.currentCandle - dt.timedelta(days=4)).replace(hour=9, minute=15)
        return self._strategy.getCandleData(symbol=self.symbol, startTime=start)

    @property
    def mtm(self):
        snapshot = self._snapshot
        if not snapshot or snapshot.get("entry_price") is None:
            return 0
        booked = float(snapshot.get("booked_pnl") or 0.0)
        open_qty = self._owned_open_qty()
        if not open_qty:
            return booked
        quote = self._quote()
        if quote is None:
            return booked
        sign = 1 if snapshot.get("side") == "buy" else -1
        return booked + (quote["close"] - snapshot["entry_price"]) * open_qty * sign

    def getState(self):
        state = {key: value for key, value in self.__dict__.items() if key != "_strategy"}
        state["state"] = self.state
        state["position"] = self.position
        return state

    def getTrade(self):
        snapshot = self._snapshot
        if not snapshot or snapshot.get("entry_price") is None:
            return {}
        sl = snapshot.get("sl_levels") or []
        target = snapshot.get("target_levels") or []
        sl_hl, sl_close = split_levels(sl)
        target_hl, target_close = split_levels(target)
        return {
            self.symbol: {
                "entryPrice": snapshot["entry_price"],
                "entrySpot": snapshot.get("entry_spot"),
                "target": target,
                "SL": sl,
                "SL_hl": sl_hl,
                "SL_close": sl_close,
                "target_hl": target_hl,
                "target_close": target_close,
                "trailRef": snapshot.get("trail_ref"),
                "hitSL": snapshot.get("hit_sl"),
                "hitTarget": snapshot.get("hit_target"),
                "primarySLIdx": snapshot.get("primary_sl"),
            }
        }
