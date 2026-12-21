from __future__ import annotations

import copy
import datetime
from contextlib import contextmanager

from core.scheduling.market_calendar import NSE_EQ, session_end
from strategy.sdk.base.strategy_common import DEFAULT_ORDER, DIRECT_PREFIX
from strategy.sdk.base.support import IST, contract_dte, epoch_ms, ist_naive, nearest_dte
from strategy.sdk.legs.client import EntriesPaused, LegError, LegUnavailable
from strategy.sdk.legs.leg import MINUTE, OPEN_STATES, LegHandler


class StrategyLegSyncMixin:
    def _stale_legs(self, today):
        ids = []
        states = ["DONE", "NA"] if self.WTonPos else ["DONE", "NA", "WT"]
        for leg_id, leg in self._Legs.items():
            if leg.selectedExp is not None:
                if self.currentDay > leg.selectedExp:
                    ids.append(leg_id)
            if leg.state in states and leg_id not in ids and leg_id not in today:
                ids.append(leg_id)
        return ids

    def _units(self, lots, lot_size):
        return lots * lot_size

    def _leg_day(self, leg):
        snapshot = leg._snapshot or {}
        names = (
            ("exit_at", "updated_at", "created_at") if snapshot.get("state") == "DONE" else ("created_at",)
        )
        for name in names:
            moment = ist_naive(snapshot.get(name))
            if moment is not None:
                return moment.date()
        return None

    def _keep_leg_names(self):
        remaining = list(self._Legs)
        names = {}
        for leg_name, leg_ids in self._LegNameDict.items():
            kept = [leg_id for leg_id in leg_ids if leg_id in remaining]
            if kept:
                names[leg_name] = kept
        self._LegNameDict = names
        for action in self.actions_all:
            self.actions_all[action]["legs"] = [i for i in self.actions_all[action]["legs"] if i in remaining]

    def _settle_final_cycles(self):
        for uid, snapshot in list(self._cycles.items()):
            if snapshot.get("state") == "DONE":
                self._cycles.pop(uid, None)
                self._unindex_cycle(uid, snapshot)
                self._position_rows.pop(uid, None)
                self._partial_remarks.pop(uid, None)
                self._settled_uids.add(uid)

    def _archive_final_cycles(self, legs=None):
        fields = {"strategy_id": self._strategy_id}
        if legs is not None:
            fields["uids"] = [leg._uid for leg in legs if leg._uid and (leg._snapshot or {}).get("final")]
            if not fields["uids"]:
                return
        try:
            self._leg_call("archive", **fields)
        except LegError as exc:
            self._log(f"Could not archive yesterday's legs: {exc}", "warning")

    def _expiry_exit_candle(self, expiry_day):
        data = self._data
        try:
            if self._kind == "mcx":
                return data.get_day_exit_datetime(expiry_day)
            return data.expiry_cutoff(expiry_day)
        except Exception:
            return None

    def _session_exit(self, segment):
        if not self.intraday:
            return None
        day = self.currentDay
        if segment == "CASH" and self._kind in ("stock", "index"):
            try:
                sessions = self._data.calendar.day(NSE_EQ, day).sessions
            except Exception:
                sessions = ()
            if sessions:
                return session_end(day, sessions[-1]).replace(tzinfo=None) - MINUTE
        try:
            return self._data.intraday_cutoff(day)
        except Exception:
            return None

    def _stop_until_ms(self):
        try:
            return epoch_ms(self._data.session_end(self.currentDay))
        except Exception:
            return None

    def _place_stops(self):
        execution = self._run_payload.get("execution") or {}
        stop = execution.get("sl_order") or {}
        if not stop.get("enabled"):
            return
        if not any(leg._uid and (leg.is_open or leg.is_WT) for leg in self._Legs.values()):
            return
        try:
            self._leg_call("stops", strategy_id=self._strategy_id, until_ms=self._stop_until_ms())
        except LegUnavailable:
            raise
        except LegError as exc:
            self._log(f"Could not place the stop orders for today: {exc}", "warning")

    def _leg_call(self, op, **fields):
        self._flush_legs()
        if op == "add" and getattr(self, "_entries_paused", False):
            raise EntriesPaused("New entries are paused.")
        return self._checked_reply(self._leg_client.call(op, **fields))

    def _checked_reply(self, reply):
        if not isinstance(reply, dict):
            raise LegError("The leg handler sent an invalid reply.")
        if reply.get("ok") is False:
            raise LegError(reply.get("error") or "The leg handler refused the request.")
        return reply

    @contextmanager
    def _leg_batch(self):
        depth = self.__dict__.get("_leg_depth", 0)
        self._leg_depth = depth + 1
        try:
            yield
        finally:
            self._leg_depth = depth
            if not depth:
                self._flush_legs()

    def _queue_leg(self, request, settle):
        if getattr(self, "_entries_paused", False):
            settle(EntriesPaused("New entries are paused."))
            return
        queue = self.__dict__.get("_leg_queue")
        if queue is None:
            queue = self._leg_queue = []
        queue.append((request, settle))
        if not self.__dict__.get("_leg_depth"):
            self._flush_legs()

    def _leg_queued(self, symbol=None):
        return any(symbol is None or request.get("symbol") == symbol for request, _ in self.__dict__.get("_leg_queue") or ())

    def _flush_legs(self, symbol=None):
        if not self._leg_queued(symbol):
            return
        queue, self._leg_queue = self._leg_queue, []
        if getattr(self, "_entries_paused", False):
            outcomes = [EntriesPaused("New entries are paused.") for _ in queue]
        else:
            outcomes = self._send_adds([request for request, _ in queue])
        raised = None
        for (_, settle), outcome in zip(queue, outcomes, strict=True):
            try:
                settle(outcome)
            except Exception as exc:
                raised = raised or exc
        if raised is not None:
            raise raised

    def _send_adds(self, requests):
        try:
            if len(requests) == 1:
                return [self._checked_reply(self._leg_client.call("add", leg=requests[0]))]
            reply = self._checked_reply(
                self._leg_client.call("add_many", strategy_id=self._strategy_id, legs=requests)
            )
        except LegError as exc:
            return [exc for _ in requests]
        results = reply.get("results")
        if not isinstance(results, list) or len(results) != len(requests):
            return [LegError("The leg handler sent an invalid reply.") for _ in requests]
        return [self._add_result(item) for item in results]

    def _add_result(self, item):
        if not isinstance(item, dict):
            return LegError("The leg handler sent an invalid reply.")
        if not item.get("ok"):
            return LegError(str(item.get("error") or "The leg handler refused add."))
        return item

    def _execution_block(self, segment):
        execution = dict(self._run_payload.get("execution") or {})
        mode = execution.get("mode") or "live"
        accounts = [
            {
                "account_id": account["account_id"],
                "multiplier": account.get("multiplier") or 1,
                **({"leverage": account["leverage"]} if account.get("leverage") else {}),
            }
            for account in execution.get("accounts") or []
            if account.get("enabled", True)
        ]
        product = execution.get("product") or "auto"
        if product == "auto":
            if self.intraday:
                product = "INTRADAY"
            else:
                product = "DELIVERY" if segment == "CASH" else "CARRYFORWARD"
        return {
            "mode": mode,
            "product": product,
            "accounts": accounts,
            "entry_order": {**DEFAULT_ORDER, **(execution.get("entry_order") or {})},
            "exit_order": {**DEFAULT_ORDER, **(execution.get("exit_order") or {})},
            **({"sl_order": execution["sl_order"]} if execution.get("sl_order") is not None else {}),
            **({"levels_from": execution["levels_from"]} if execution.get("levels_from") is not None else {}),
            **({"hedge_first": True} if execution.get("hedge_first") else {}),
        }

    def _sync_legs(self, snapshots):
        for snapshot in snapshots or []:
            self._receive(snapshot, rebuild=False)
        self._rebuild_positions()

    def _receive(self, snapshot, leg=None, rebuild=True):
        if not snapshot or not snapshot.get("uid"):
            return
        uid = snapshot["uid"]
        if uid in self._settled_uids:
            return
        previous = self._cycles.get(uid)
        if previous is not None and (snapshot.get("version") or 0) < (previous.get("version") or 0):
            return
        if leg is None and self._unchanged(previous, snapshot):
            return
        self._supersede(snapshot)
        if previous is not None:
            self._unindex_cycle(uid, previous)
        self._cycles[uid] = snapshot
        self._cycle_uids.setdefault(snapshot.get("leg_id"), {})[uid] = None
        self._book_closed(snapshot)
        if leg is not None:
            leg._update(snapshot)
        else:
            self._route(snapshot)
        if rebuild:
            self._rebuild_positions()

    def _route(self, snapshot):
        leg_id = snapshot.get("leg_id")
        if not leg_id or str(leg_id).startswith(DIRECT_PREFIX) or snapshot["uid"] in self._dropped_uids:
            return
        mirror = self._Legs.get(leg_id)
        if mirror is not None:
            mirror._update(snapshot)
            return
        leg = (self.leg_handler_class or LegHandler)._from_snapshot(self, snapshot)
        self._Legs[leg_id] = leg
        self._LegNameDict.setdefault(leg.legName, []).append(leg_id)
        self._log(f"Adopted leg {leg.legName or leg_id} ({leg.symbol}, {leg.state}) from the leg handler.")

    def _unchanged(self, previous, snapshot):
        if previous is None or snapshot.get("version") is None:
            return False
        if previous.get("version") != snapshot.get("version") or previous != snapshot:
            return False
        leg_id = snapshot.get("leg_id")
        if not leg_id or self._direct(snapshot) or snapshot["uid"] in self._dropped_uids:
            return True
        mirror = self._Legs.get(leg_id)
        if mirror is None or mirror._snapshot != snapshot:
            return False
        return mirror._entry_captured or snapshot.get("entry_price") is None

    def _unindex_cycle(self, uid, snapshot):
        uids = self._cycle_uids.get(snapshot.get("leg_id"))
        if uids is not None:
            uids.pop(uid, None)
            if not uids:
                del self._cycle_uids[snapshot.get("leg_id")]

    def _leg_cycles(self, leg_id):
        for uid in list(self._cycle_uids.get(leg_id, ())):
            older = self._cycles.get(uid)
            if older is not None and older.get("leg_id") == leg_id:
                yield uid, older

    def _supersede(self, snapshot):
        for uid, older in list(self._leg_cycles(snapshot.get("leg_id"))):
            if (
                uid != snapshot["uid"]
                and older.get("leg_id") == snapshot.get("leg_id")
                and (older.get("cycle") or 0) < (snapshot.get("cycle") or 0)
                and older.get("state") != "DONE"
            ):
                price = older.get("ltp")
                if price is None:
                    price = self._close_price(older.get("symbol"))
                closed = {
                    **older,
                    "state": "DONE",
                    "position": False,
                    "exit_price": price if price is not None else older.get("entry_price"),
                    "exit_remark": f"Superseded by cycle {snapshot.get('cycle')}",
                    "exit_reason": older.get("exit_reason") or "superseded",
                }
                self._cycles[uid] = closed
                self._book_closed(closed)

    def _close_price(self, symbol):
        try:
            quote = self._data.getTimestampData(symbol=symbol, timeframe=1)
        except Exception:
            return None
        if not quote:
            return None
        return quote.get("close")

    def _direct(self, snapshot):
        return str(snapshot.get("leg_id") or "").startswith(DIRECT_PREFIX)

    def _row_time(self, value):
        moment = ist_naive(value)
        if moment is not None:
            return moment
        candle = getattr(self._data, "_currentCandle", None)
        if candle is not None:
            return candle + datetime.timedelta(seconds=59)
        return datetime.datetime.now(IST).replace(tzinfo=None)

    def _position_row(self, snapshot):
        uid = snapshot["uid"]
        row = self._position_rows.get(uid)
        if row is not None:
            return row
        entry_time = self._row_time(snapshot.get("entry_at"))
        entry = float(snapshot["entry_price"])
        lot_size = snapshot.get("lot_size") or 1
        lots = snapshot.get("open_lots")
        lots = snapshot.get("lots") if lots is None else lots
        row = {
            "entryTime": entry_time,
            "entryDate": entry_time.date(),
            "entryPrice": entry,
            "symbol": snapshot.get("symbol"),
            "qty": self._units(lots, lot_size),
            "lots": lots,
            "transactionType": snapshot.get("side"),
            "tag": snapshot.get("tag") or "",
            "entryRemarks": snapshot.get("remark") or "",
            "DTE": contract_dte(self._data, snapshot.get("symbol"), entry_time),
            "nearestDTE": nearest_dte(self._data, entry_time, self._analysis_exp_type()),
            "max_price": entry,
            "max_price_time": entry_time,
            "min_price": entry,
            "min_price_time": entry_time,
            "metadata": self._market_snapshot_metadata(prefix="entry"),
            "_uid": uid,
        }
        if self._kind == "mcx":
            row["multiplier"] = lot_size
        if not self._direct(snapshot):
            row["_leg_id"] = snapshot.get("leg_id")
        self._position_rows[uid] = row
        return row

    def _rebuild_positions(self):
        rows = []
        open_uids = set()
        for uid, snapshot in self._cycles.items():
            if snapshot.get("state") not in OPEN_STATES or snapshot.get("entry_price") is None:
                continue
            lots = snapshot.get("open_lots")
            lots = snapshot.get("lots") if lots is None else lots
            if not lots or lots <= 0:
                continue
            row = self._position_row(snapshot)
            row["lots"] = lots
            row["qty"] = self._units(lots, snapshot.get("lot_size") or 1)
            rows.append(row)
            open_uids.add(uid)
        for uid in list(self._position_rows):
            if uid not in open_uids:
                self._position_rows.pop(uid, None)
        self.position = rows

    def _book_closed(self, snapshot):
        entry = snapshot.get("entry_price")
        if entry is None:
            return
        uid = snapshot["uid"]
        total = snapshot.get("lots") or 0
        if snapshot.get("state") == "DONE":
            closed = total
        else:
            open_lots = snapshot.get("open_lots")
            closed = total - (total if open_lots is None else open_lots)
        previous_lots, previous_booked = self._closed_seen.get(uid, (0, 0.0))
        if closed <= previous_lots:
            return
        delta = closed - previous_lots
        lot_size = snapshot.get("lot_size") or 1
        qty = self._units(delta, lot_size)
        sign = 1 if snapshot.get("side") == "buy" else -1
        booked = float(snapshot.get("booked_pnl") or 0.0)
        exit_price = snapshot.get("exit_price")
        final = snapshot.get("state") == "DONE"
        if final and previous_lots == 0 and exit_price is not None:
            price = float(exit_price)
        elif booked != previous_booked:
            price = float(entry) + (booked - previous_booked) / (qty * sign)
        elif exit_price is not None:
            price = float(exit_price)
        else:
            price = snapshot.get("ltp")
            if price is None:
                price = self._close_price(snapshot.get("symbol"))
            price = float(entry if price is None else price)
        self._closed_seen[uid] = (closed, booked)
        row = self._position_row(snapshot)
        if final:
            remark = snapshot.get("exit_remark") or snapshot.get("exit_reason") or ""
            moment = self._row_time(snapshot.get("exit_at") or snapshot.get("updated_at"))
        else:
            remark = self._partial_remarks.pop(uid, "Partial exit")
            moment = self._row_time(snapshot.get("updated_at"))
        self.intradayTrades.append(
            self._trade_row(snapshot, row, delta, qty, float(entry), price, remark, moment)
        )

    def _trade_row(self, snapshot, row, lots, qty, entry, price, remark, moment):
        decimals = self.price_decimals
        buy = snapshot.get("side") == "buy"
        pnl = (price - entry) * qty if buy else (entry - price) * qty
        high = row.get("max_price", entry)
        low = row.get("min_price", entry)
        if buy:
            max_pnl, min_pnl = (high - entry) * qty, (low - entry) * qty
            max_time, min_time = row.get("max_price_time"), row.get("min_price_time")
        else:
            max_pnl, min_pnl = (entry - low) * qty, (entry - high) * qty
            max_time, min_time = row.get("min_price_time"), row.get("max_price_time")
        metadata = copy.deepcopy(row.get("metadata") or {})
        metadata.update(self._market_snapshot_metadata(prefix="exit"))
        trade = {
            "entryTime": row["entryTime"],
            "symbol": row["symbol"],
            "entryDate": row["entryDate"],
            "entryPrice": round(entry, decimals),
            "qty": qty,
            "lots": lots,
            "transactionType": snapshot.get("side"),
            "tag": row.get("tag", ""),
            "entryRemarks": row.get("entryRemarks", ""),
            "exitTime": moment,
            "exitDate": moment.date(),
            "exitPrice": round(price, decimals),
            "pnl": round(pnl, 2),
            "maxPnl": round(float(max_pnl), 2),
            "maxPnlTime": max_time,
            "minPnl": round(float(min_pnl), 2),
            "minPnlTime": min_time,
            "exitRemarks": self._trim_remark(remark),
            "exitReason": snapshot.get("exit_reason"),
            "DTE": row.get("DTE"),
            "exitDTE": contract_dte(self._data, row["symbol"], moment),
            "nearestDTE": row.get("nearestDTE"),
            "exitNearestDTE": nearest_dte(self._data, moment, self._analysis_exp_type()),
            "metadata": metadata,
            "_uid": snapshot["uid"],
        }
        if "multiplier" in row:
            trade["multiplier"] = row["multiplier"]
        if "_leg_id" in row:
            trade["_leg_id"] = row["_leg_id"]
        return trade

    def _mirror_of(self, uid):
        for leg in self._Legs.values():
            if leg._uid == uid:
                return leg
        return None
