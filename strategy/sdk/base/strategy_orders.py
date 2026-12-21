from __future__ import annotations

import uuid

from strategy.sdk.base.strategy_common import DIRECT_PREFIX, MCX_ORDER_ARGS, ORDER_ARGS
from strategy.sdk.base.support import (
    CONTINUOUS_SUFFIXES,
    epoch_ms,
    field,
    is_option_symbol,
    parse_date,
    plain_number,
    whole,
)
from strategy.sdk.legs.client import EntriesPaused
from strategy.sdk.legs.leg import EXIT_GRACE, MINUTE, WHOLE_LOTS


class StrategyOrdersMixin:
    def _trim_remark(self, remark):
        return str(remark if remark is not None else "")[:100]

    def _trim_order_tag(self, tag):
        return str(tag if tag is not None else "")[:100]

    def _order_lot_size(self, symbol):
        return whole(field(self._data.resolve(symbol), "lot_size")) or 1

    def _direct_segment(self, symbol):
        if is_option_symbol(symbol):
            return "OPT"
        if str(symbol).endswith("FUT") or str(symbol).endswith(CONTINUOUS_SUFFIXES):
            return "FUT"
        return "CASH"

    def _direct_request(self, symbol, side, lots, lot_size, record, remark, tag):
        segment = self._direct_segment(symbol)
        expiry = parse_date(field(record, "expiry")) if segment != "CASH" else None
        expiry_exit = self._expiry_exit_candle(expiry) if expiry else None
        session_exit = self._session_exit(segment)
        return {
            "strategy_id": self._strategy_id,
            "run_id": self._run_id,
            "strategy_name": self._strategy_name,
            "leg_id": f"{DIRECT_PREFIX}{uuid.uuid4().hex}",
            "name": None,
            "instrument": field(record, "key"),
            "symbol": symbol,
            "display": field(record, "display_name") or symbol,
            "underlying": getattr(self._data, "underlying_key", None),
            "segment": segment,
            "option_type": symbol[-2:] if segment == "OPT" else None,
            "strike": plain_number(field(record, "strike")),
            "expiry": expiry.isoformat() if expiry else None,
            "side": side,
            "lots": lots,
            "lot_size": lot_size,
            "tick_size": plain_number(field(record, "tick_size")),
            "sl": {"isSL": False},
            "target": {"isTarget": False},
            "trail": {"isTrailSL": False, "trailSLon": "val", "trailSL_X": 0, "trailSL_Y": 0},
            "wait": {"isWT": False, "wtOn": "val-up", "wtVal": 0},
            "reentry_sl": {"isReEntry": False},
            "reentry_tg": {"isReEntry": False},
            "squareoff": "this",
            "check": "tick" if self.SLonhighLow else "close",
            "expiry_exit_at_ms": epoch_ms(expiry_exit + MINUTE + EXIT_GRACE) if expiry_exit else None,
            "session_exit_at_ms": epoch_ms(session_exit + EXIT_GRACE) if session_exit else None,
            "stop_until_ms": self._stop_until_ms(),
            "auto_rollover": False,
            "remark": remark,
            "tag": tag,
            "execution": self._execution_block(segment),
        }

    def _positional_order_args(self, args):
        order = MCX_ORDER_ARGS if self._kind == "mcx" else ORDER_ARGS
        if len(args) > len(order):
            raise TypeError(f"placeOrder takes at most {len(order) + 4} positional arguments.")
        return dict(zip(order, args, strict=False))

    def placeOrder(
        self,
        symbol,
        transactionType,
        qty,
        lots=None,
        *args,
        price=None,
        remark="",
        tag="",
        candle="current",
        tf=None,
        multiplier=None,
        underlying=None,
    ):
        if self._reject_order_in_new_day("placeOrder"):
            return False
        if args:
            given = self._positional_order_args(args)
            price = given.get("price", price)
            remark = given.get("remark", remark)
            tag = given.get("tag", tag)
            candle = given.get("candle", candle)
            tf = given.get("tf", tf)
            multiplier = given.get("multiplier", multiplier)
        self._check_underlying(underlying)
        self._note_price("placeOrder", price)
        symbol = self._aliased(symbol)
        remark = self._trim_remark(remark)
        tag = self._trim_order_tag(tag)
        side = str(transactionType).lower()
        record = self._data.resolve(symbol)
        lot_size = whole(field(record, "lot_size")) or 1
        if qty is None and lots is not None:
            qty = lots * lot_size
        if qty is None or qty <= 0:
            raise ValueError("placeOrder needs a positive qty")
        opposite = "buy" if side == "sell" else "sell"
        self._flush_legs(symbol)
        remaining = qty
        plan = []
        for row in self.position:
            if remaining <= 0:
                break
            if row["symbol"] != symbol or row["transactionType"] != opposite:
                continue
            snapshot = self._cycles.get(row["_uid"]) or {}
            row_lot_size = snapshot.get("lot_size") or lot_size
            take = min(remaining, row["qty"])
            if take < row["qty"]:
                close_lots = whole(take / row_lot_size)
                if not close_lots:
                    self._log(
                        f"placeOrder qty {qty} isn't a whole number of lots of {symbol}. {WHOLE_LOTS}",
                        "error",
                    )
                    return False
                plan.append((row["_uid"], close_lots, False))
            else:
                plan.append((row["_uid"], None, True))
            remaining -= take
        open_lots = None
        if remaining > 0:
            open_lots = whole(remaining / lot_size)
            if not open_lots:
                self._log(
                    f"placeOrder qty {qty} isn't a multiple of the lot size {lot_size} of {symbol}. {WHOLE_LOTS}",
                    "error",
                )
                return False
        self._sync_position_extremes(symbol=symbol)
        reference_price = None
        for uid, close_lots, full in plan:
            mirror = self._mirror_of(uid)
            if full:
                reply = self._leg_call("exit", uid=uid, remark=remark, reason="strategy")
                if mirror is not None:
                    mirror._mark_stopped()
            else:
                self._partial_remarks[uid] = remark
                reply = self._leg_call("partial_exit", uid=uid, lots=close_lots, remark=remark)
            snapshot = reply.get("leg") or {}
            self._receive(snapshot)
            reference_price = snapshot.get("exit_price") or snapshot.get("ltp") or reference_price
        if open_lots:
            request = self._direct_request(symbol, side, open_lots, lot_size, record, remark, tag)
            replies = []
            self._queue_leg(request, lambda outcome: replies.append(self._direct_added(symbol, outcome)))
            self._flush_legs()
            snapshot = (replies[0] if replies else {}).get("leg") or {}
            reference_price = snapshot.get("entry_price") or reference_price
        if reference_price is None:
            reference_price = self._close_price(symbol)
        return float(reference_price) if reference_price is not None else None

    def _direct_added(self, symbol, outcome):
        if isinstance(outcome, EntriesPaused):
            self._log(f"New entries are paused: {symbol} was not opened.", "warning")
            return {}
        if isinstance(outcome, Exception):
            raise outcome
        self._receive(outcome.get("leg") or {})
        return outcome

    def place_direct_order(
        self,
        symbol,
        side,
        quantity,
        lots=None,
        *args,
        price=None,
        remark="",
        tag="",
        candle="current",
        timeframe=None,
        multiplier=None,
    ):
        if args:
            given = self._positional_order_args(args)
            price = given.get("price", price)
            remark = given.get("remark", remark)
            tag = given.get("tag", tag)
            candle = given.get("candle", candle)
            timeframe = given.get("tf", timeframe)
            multiplier = given.get("multiplier", multiplier)
        return self.placeOrder(
            symbol=symbol,
            transactionType=side,
            qty=quantity,
            lots=lots,
            price=price,
            remark=remark,
            tag=tag,
            candle=candle,
            tf=timeframe,
            multiplier=multiplier,
        )
