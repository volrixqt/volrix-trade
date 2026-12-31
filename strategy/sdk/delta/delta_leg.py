from __future__ import annotations

import datetime as dt
import math

from strategy.sdk.base.support import IST, epoch_ms, ist_naive, json_safe, plain_number
from strategy.sdk.delta.delta_contracts import (
    daily_cycle_expiry,
    expiry_exit_candle,
    parse_symbol,
    resolve_quantity,
    try_parse,
    units,
)
from strategy.sdk.legs.client import LegError, LegUnavailable
from strategy.sdk.legs.leg import EXIT_GRACE, MINUTE, OPEN_STATES, LegHandler

DAILY = {"expType": "daily", "expNo": 0}
NO_REENTRY = {"isReEntry": False, "reEntryOn": "asap", "reEntryVal": 0, "reEntryMaxNo": 0}


class Hidden:
    def __set_name__(self, owner, name):
        self.name = name

    def __get__(self, instance, owner=None):
        raise AttributeError(self.name)


def visible(instance, names):
    return [name for name in names if name in instance.__dict__ or hasattr(type(instance), name)]


def contract_fields(strategy, record, lots):
    data = strategy._data
    expiry_at = record.expiry_at
    segment = "OPT" if record.instrument_type in ("CE", "PE") else "FUT"
    session_exit = None
    if strategy.intraday:
        end = data.session_end(strategy.currentDay)
        session_exit = epoch_ms(end + EXIT_GRACE) if end is not None else None
    return {
        "instrument": record.key,
        "symbol": data.contract_symbol(record.symbol),
        "display": record.display_name,
        "underlying": data.underlying_key,
        "segment": segment,
        "option_type": record.instrument_type if segment == "OPT" else None,
        "strike": plain_number(record.strike),
        "expiry": record.expiry.isoformat() if record.expiry else None,
        "expiry_at": expiry_at.replace(tzinfo=IST).isoformat() if expiry_at else None,
        "lots": int(lots),
        "lot_size": record.lot_size,
        "tick_size": record.tick_size,
        "currency": "USD",
        "expiry_exit_at_ms": (
            epoch_ms(expiry_exit_candle(expiry_at) + MINUTE + EXIT_GRACE) if expiry_at else None
        ),
        "session_exit_at_ms": session_exit,
    }


class DeltaLegHandler(LegHandler):
    _expiry_exit_remark = "Exiting option before Delta settlement"
    multiplier = Hidden()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.segment not in {"OPT", "FUT", "PERP"}:
            raise ValueError("Delta segment must be OPT, FUT or PERP")
        if self.segment == "OPT":
            self._strategy._data._select_expiry(**self.expiry)
        elif self.expiry != DAILY:
            raise ValueError("Delta perpetual legs have no expiry; omit expiry")
        if self.symbol:
            asset, _, _, side = parse_symbol(self.symbol)
            if (
                asset != self._strategy.symbolName
                or (self.segment == "OPT" and side != self.optionType)
                or (self.segment != "OPT" and side != "PERP")
            ):
                raise ValueError("Delta symbol must match the leg asset, segment and option type")
        if self.trailSL.get("isTrailSL"):
            x, y = self.trailSL.get("trailSL_X"), self.trailSL.get("trailSL_Y")
            if (
                self.trailSL.get("trailSLon") not in {"val", "%"}
                or isinstance(x, bool)
                or isinstance(y, bool)
                or not isinstance(x, (int, float))
                or not isinstance(y, (int, float))
                or not math.isfinite(x)
                or not math.isfinite(y)
                or x <= 0
                or y <= 0
                or (self.trailSL["trailSLon"] == "%" and x >= 100)
            ):
                raise ValueError(
                    "Delta trailing steps must be finite and positive; percentage X must be below 100"
                )

    @classmethod
    def _from_snapshot(cls, strategy, snapshot):
        leg = super()._from_snapshot(strategy, snapshot)
        size = snapshot.get("lot_size") or strategy._data.getLotSize()
        lots = int(snapshot.get("lots") or 0)
        leg._multiplier = None
        leg.lots = lots
        leg.qty = units(lots, size) if lots else 0
        if not isinstance(snapshot.get("expiry_spec"), dict) or not snapshot["expiry_spec"].get("expType"):
            leg.expiry = dict(DAILY)
        if leg.segment != "OPT":
            leg.segment = "FUT"
        return leg

    def __dir__(self):
        return visible(self, super().__dir__())

    def _resolve_quantity(self, qty, lots):
        strategy = self._strategy
        return resolve_quantity(strategy.symbolName, qty, lots, strategy._data.getLotSize())

    def getExpFromSymbol(self, symbol):
        parsed = try_parse(symbol) if symbol else None
        return parsed[1].date() if parsed and parsed[1] else None

    def getStrikeFromSymbol(self, symbol):
        parsed = try_parse(symbol) if symbol else None
        return parsed[2] if parsed else None

    @property
    def selectedExpiry(self):
        parsed = try_parse(self.symbol) if self.symbol else None
        return parsed[1] if parsed else None

    def _LegHandler__getSymbol(self):
        strategy = self._strategy
        if self.symbol is None:
            if self.segment in {"FUT", "PERP"}:
                self.symbol = strategy.getFutSymbol(0)
            elif self.segment == "OPT":
                self.symbol = strategy.getOptSymbol(
                    {
                        "by": self.strikeSelection["strikeBy"],
                        "at": self.strikeSelection["strikeVal"],
                        "roundoff": self.strikeSelection.get("roundoff"),
                    },
                    self.expiry,
                    self.optionType,
                    self.strikeSelection.get("asof"),
                )
            else:
                raise ValueError("Delta segment must be OPT, FUT or PERP")
        self.selectedExp = self.getExpFromSymbol(self.symbol) if self.symbol else None
        return self.symbol

    def _clock(self):
        return self._strategy.currentCandle + MINUTE

    def _past_cutoff(self):
        expiry = self.selectedExpiry
        if expiry is None:
            return False
        return self._strategy.currentCandle >= expiry_exit_candle(expiry)

    def _add_request(self):
        strategy = self._strategy
        record = strategy._data.resolve(self.symbol)
        if self.selectedExp is None and record.expiry is not None:
            self.selectedExp = record.expiry
        fields = contract_fields(strategy, record, self.lots)
        return {
            "strategy_id": strategy._strategy_id,
            "run_id": strategy._run_id,
            "strategy_name": strategy._strategy_name,
            "leg_id": self.legID,
            "name": self.legName,
            **fields,
            "side": str(self.transType).lower(),
            "sl": json_safe(self.SL),
            "target": json_safe(self.target),
            "trail": json_safe(self.trailSL),
            "wait": json_safe(self.waitTrade),
            "reentry_sl": json_safe(self.reEntrySL),
            "reentry_tg": json_safe(self.reEntryTg),
            "squareoff": self._squareoff_field(),
            "check": "tick" if self.SLonhighLow else "close",
            "stop_until_ms": strategy._stop_until_ms(),
            "auto_rollover": bool(self.autoRollover),
            **self._replay_fields(),
            "remark": strategy._trim_remark(self.entryRemark),
            "tag": strategy._trim_order_tag(self.tag),
            "execution": strategy._execution_block(fields["segment"]),
        }

    def _capture_entry(self, snapshot):
        super()._capture_entry(snapshot)
        if self.segment != "OPT":
            self._entry_greeks["delta"] = None
        expiry = self.selectedExpiry
        entry_time = ist_naive(snapshot.get("entry_at")) or self._strategy.currentCandle
        self._entry_dte = (expiry.date() - entry_time.date()).days if expiry else None

    def _open_lots(self):
        snapshot = self._snapshot
        if not snapshot or snapshot.get("state") not in OPEN_STATES:
            return 0
        open_lots = snapshot.get("open_lots")
        return int(snapshot.get("lots") or 0) if open_lots is None else int(open_lots)

    def _owned_open_qty(self):
        lots = self._open_lots()
        if not lots:
            return 0
        return units(lots, self._snapshot.get("lot_size") or self._strategy._data.getLotSize())

    def partialExit(self, qty=None, lots=None, price=None, remark="Partial exit"):
        qty, lots = self._partial_exit_size(qty, lots)
        self._strategy._note_price("partialExit", price)
        self._settle()
        if not (self.position and self.is_open):
            return False
        remaining = self._open_lots()
        if not remaining:
            return False
        if lots >= remaining:
            self.exitTrade(price=price, remark=remark)
            return not self.position
        uid = self._uid
        text = self._strategy._trim_remark(remark)
        self._strategy._partial_remarks[uid] = text
        try:
            self._send("partial_exit", lots=int(lots), remark=text)
        except LegUnavailable:
            self._strategy._partial_remarks.pop(uid, None)
            raise
        except LegError as exc:
            self._strategy._partial_remarks.pop(uid, None)
            self._strategy.log(f"Partial exit of leg {self.legName or self.legID} not sent: {exc}", "warning")
            return False
        return True

    def rollover(
        self, strikeSelection=None, SL=None, target=None, reEntrySL=None, reEntryTg=None, waitTrade=None
    ):
        if self.segment != "OPT":
            raise ValueError("Delta perpetuals cannot roll to another expiry")
        self._settle()
        if not self.position or self._rolled_over:
            return False
        strategy = self._strategy
        fetch = strategy._data.dataFetch
        current = self.selectedExpiry
        kind = self.expiry["expType"]
        choices = fetch.sorted_exp(strategy.currentCandle)[kind]
        candidates = [(i, e) for i, e in enumerate(choices) if e > current]
        if kind == "daily":
            following = current + dt.timedelta(days=1)
            candidates = [(i, e) for i, e in candidates if e == following]
        if not candidates:
            self.exitTrade(remark="No next Delta expiry available for rollover")
            return False
        original = dict(self.expiry)
        target_expiry = candidates[0][1]
        clock = self._clock()
        number = (target_expiry - daily_cycle_expiry(clock)).days if kind == "daily" else candidates[0][0]
        selection = strikeSelection or (
            {"strikeBy": "strike", "strikeVal": self.getStrikeFromSymbol(self.symbol)}
            if self._init_symbol
            else self.strikeSelection
        )
        config = dict(
            transactionType=self.transType,
            optionType=self.optionType,
            qty=self.qty,
            lots=self.lots,
            symbol=None,
            strikeSelection=selection,
            expiry={**original, "expNo": number},
            SL=self.SL if SL is None else SL,
            target=self.target if target is None else target,
            trailSL=self.trailSL,
            reEntrySL=dict(NO_REENTRY) if reEntrySL is None else reEntrySL,
            reEntryTg=dict(NO_REENTRY) if reEntryTg is None else reEntryTg,
            waitTrade={"isWT": False} if waitTrade is None else waitTrade,
            segment=self.segment,
            entryValidity=self.entryValidity,
            squareoff=self.squareoff,
            remark=f"Rollover Entry | {self.entryRemark}",
            tag=self.tag,
            legID=self.legID,
            legName=self.legName,
            autoRollover=self.autoRollover,
        )
        self.exitTrade(remark="Rollover - Squaring off current position")
        if self.position:
            return False

        def enter_rollover():
            stamp = strategy.currentCandle
            now = stamp + MINUTE
            if now >= expiry_exit_candle(target_expiry):
                return
            if original["expType"] == "daily":
                config["expiry"]["expNo"] = (target_expiry - daily_cycle_expiry(now)).days
            else:
                active = fetch.sorted_exp(now, observed_until=stamp)[original["expType"]]
                if target_expiry not in active:
                    return
                config["expiry"]["expNo"] = active.index(target_expiry)
            strategy.addLeg(**config)

        strategy._triggers.append(enter_rollover)
        self._rolled_over = True
        return True

    @property
    def DTE(self):
        expiry = self.selectedExpiry
        return (expiry.date() - self._clock().date()).days if expiry else None

    @property
    def entry_calendar_DTE(self):
        return self.entry_DTE

    @property
    def calendar_DTE(self):
        return self.DTE

    def _entry_greek(self, name):
        if self.segment != "OPT":
            return None
        return self._entry_greeks.get(name)

    def _current_greek(self, name):
        if self.segment != "OPT" or not self.symbol:
            return None
        quote = self._quote()
        return quote.get(name) if quote else None

    @property
    def current_close(self):
        quote = self._quote() if self.symbol else None
        return quote.get("close") if quote else None

    @property
    def minutes_post_entry(self):
        if self._entry_Time is None:
            return None
        moment = dt.datetime.fromisoformat(self._entry_Time)
        return round((self._clock() - moment).total_seconds() / 60)

    def data(self):
        start = dt.datetime.combine(self._strategy.currentDay - dt.timedelta(days=4), dt.time())
        return self._strategy.getCandleData(symbol=self.symbol, startTime=start) if self.symbol else None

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
        if not quote or quote.get("close") is None:
            return None
        sign = 1 if snapshot.get("side") == "buy" else -1
        return booked + (quote["close"] - snapshot["entry_price"]) * open_qty * sign


__all__ = ["DeltaLegHandler", "Hidden", "contract_fields", "visible"]
