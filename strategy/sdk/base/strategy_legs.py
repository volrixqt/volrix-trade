from __future__ import annotations

import uuid

from strategy.sdk.base.support import CONTINUOUS_SUFFIXES, DEFAULT_SEGMENT, resolve_quantity_alias
from strategy.sdk.legs.leg import (
    DEFAULT_EXPIRY,
    DEFAULT_REENTRY_SL,
    DEFAULT_REENTRY_TG,
    DEFAULT_SL,
    DEFAULT_STRIKE_SELECTION,
    DEFAULT_TARGET,
    DEFAULT_TRAIL,
    DEFAULT_WAIT,
    LegHandler,
)


class StrategyLegsMixin:
    def is_LEG(self, legName):
        if self._LegNameDict.get(legName):
            legID = self._LegNameDict[legName][-1]
            if legID in self._Legs:
                return True
        else:
            return False

    def has_leg(self, leg_name):
        return self.is_LEG(legName=leg_name)

    def LEG(self, legID):
        if legID in self._Legs:
            return self._Legs[legID]
        return None

    def get_leg_by_id(self, leg_id):
        return self.LEG(legID=leg_id)

    def getLEGIDs(self, legName):
        if self._LegNameDict.get(legName):
            return self._LegNameDict[legName]
        return None

    def get_leg_ids(self, leg_name):
        return self.getLEGIDs(legName=leg_name)

    def getLegData(self, legName):
        legids = self.getLEGIDs(legName)
        if legids:
            return self._Legs[legids[-1]].data()
        return None

    def get_leg_data(self, leg_name):
        return self.getLegData(legName=leg_name)

    def TrailLegSL(self, legName, SLvalue):
        for leg in self.getLEGIDs(legName=legName):
            if leg in self._Legs:
                self._Legs[leg].modifySLTG(toModify="SL", value=SLvalue)

    def update_leg_stop_loss(self, leg_name, stop_loss_value):
        return self.TrailLegSL(legName=leg_name, SLvalue=stop_loss_value)

    def trail_leg_sl(self, leg_name, stop_loss_value):
        return self.TrailLegSL(legName=leg_name, SLvalue=stop_loss_value)

    def squareoffLeg(self, legName):
        for leg in self.getLEGIDs(legName=legName):
            if leg in self._Legs:
                self._Legs[leg].exitTrade()

    def exit_leg_by_name(self, leg_name):
        return self.squareoffLeg(legName=leg_name)

    def _named_legs(self, legName):
        legs = self.getLEGIDs(legName=legName)
        if not legs and legName in self._Legs:
            legs = [legName]
        return legs or []

    def partialExitLeg(self, legName, qty=None, lots=None, price=None, remark="Partial exit"):
        affected = []
        for leg in list(self._named_legs(legName)):
            leg_obj = self._Legs.get(leg)
            if leg_obj is not None and leg_obj.partialExit(qty=qty, lots=lots, price=price, remark=remark):
                affected.append(leg)
        return affected

    def partial_exit_leg(self, leg_name, quantity=None, lots=None, price=None, remark="Partial exit"):
        return self.partialExitLeg(legName=leg_name, qty=quantity, lots=lots, price=price, remark=remark)

    def stop_reentry(self, legName, freeze_wait_trade=True, cancel_wait_trade=True):
        affected = []
        for leg in self._named_legs(legName):
            if leg in self._Legs:
                self._Legs[leg].stop_reentry(
                    freeze_wait_trade=freeze_wait_trade, cancel_wait_trade=cancel_wait_trade
                )
                affected.append(leg)
        return affected

    def stop_leg_reentry(self, leg_name, freeze_wait_trade=True, cancel_wait_trade=True):
        return self.stop_reentry(
            legName=leg_name, freeze_wait_trade=freeze_wait_trade, cancel_wait_trade=cancel_wait_trade
        )

    def rolloverLeg(
        self,
        legName,
        strikeSelection=None,
        SL=None,
        target=None,
        reEntrySL=None,
        reEntryTg=None,
        waitTrade=None,
    ):
        affected = []
        for leg in self._named_legs(legName):
            if leg in self._Legs:
                result = self._Legs[leg].rollover(
                    strikeSelection=strikeSelection,
                    SL=SL,
                    target=target,
                    reEntrySL=reEntrySL,
                    reEntryTg=reEntryTg,
                    waitTrade=waitTrade,
                )
                if result:
                    affected.append(leg)
        return affected

    def rollover_leg(
        self,
        leg_name,
        strike_selection=None,
        stop_loss=None,
        target=None,
        stop_loss_reentry=None,
        target_reentry=None,
        wait_trade=None,
    ):
        return self.rolloverLeg(
            legName=leg_name,
            strikeSelection=strike_selection,
            SL=stop_loss,
            target=target,
            reEntrySL=stop_loss_reentry,
            reEntryTg=target_reentry,
            waitTrade=wait_trade,
        )

    def stop_reentry_all(self, freeze_wait_trade=True, cancel_wait_trade=True):
        self._flush_legs()
        affected = []
        for leg_id, leg_obj in list(self._Legs.items()):
            if leg_obj.state in ["DONE", "NA"]:
                continue
            leg_obj.stop_reentry(freeze_wait_trade=freeze_wait_trade, cancel_wait_trade=cancel_wait_trade)
            affected.append(leg_id)
        return affected

    def stop_all_leg_reentries(self, freeze_wait_trade=True, cancel_wait_trade=True):
        return self.stop_reentry_all(freeze_wait_trade=freeze_wait_trade, cancel_wait_trade=cancel_wait_trade)

    def getLeg(self, legName):
        legs = self.getLEGIDs(legName=legName)
        if legs:
            return self._Legs[legs[-1]]
        return None

    def get_latest_leg(self, leg_name):
        return self.getLeg(legName=leg_name)

    def addLeg(
        self,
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
        segment=DEFAULT_SEGMENT,
        entryValidity="DAY",
        squareoff="this | all | [1,3,4]",
        remark="Entrying Leg",
        tag="",
        legID=None,
        legName=None,
        autoRollover=False,
        *,
        quantity=None,
        underlying=None,
        **kwargs,
    ):
        if self._reject_order_in_new_day("addLeg"):
            return None
        self._check_underlying(underlying)
        if underlying is not None:
            kwargs = {**kwargs, "underlying": underlying}
        return self._add_leg(
            transactionType,
            optionType,
            qty,
            lots,
            symbol,
            strikeSelection,
            expiry,
            target,
            SL,
            trailSL,
            reEntryTg,
            reEntrySL,
            waitTrade,
            segment,
            entryValidity,
            squareoff,
            remark,
            tag,
            legID,
            legName,
            autoRollover,
            quantity,
            kwargs,
        )

    def _add_leg(
        self,
        transactionType,
        optionType,
        qty,
        lots,
        symbol,
        strikeSelection,
        expiry,
        target,
        SL,
        trailSL,
        reEntryTg,
        reEntrySL,
        waitTrade,
        segment,
        entryValidity,
        squareoff,
        remark,
        tag,
        legID,
        legName,
        autoRollover,
        quantity,
        kwargs,
    ):
        qty = resolve_quantity_alias(qty, quantity)
        symbol = self._aliased(symbol)
        if self._kind == "stock":
            if segment is DEFAULT_SEGMENT and legID in self._Legs:
                segment = self._Legs[legID].segment
            if not expiry or expiry is DEFAULT_EXPIRY:
                expiry = {"expType": "monthly", "expNo": 0}
            self._monthly(expiry["expType"])
            if symbol and str(symbol).endswith(CONTINUOUS_SUFFIXES):
                raise ValueError(
                    "Continuous futures are indicator/data series; trade an explicit dated FUT or monthly FUT rank"
                )
        elif isinstance(expiry, dict) and expiry.get("expType") == "quarterly" and self._kind == "index":
            if segment == "FUT":
                raise ValueError("expType='quarterly' selects index options, not continuous futures")
            expiry = {**expiry, "expNo": 0}
        leg_id = str(uuid.uuid4()) if not legID else legID
        leg = (self.leg_handler_class or LegHandler)(
            strategy=self,
            SLonhighLow=self.SLonhighLow,
            transactionType=transactionType,
            optionType=optionType,
            qty=qty,
            lots=lots,
            symbol=symbol,
            strikeSelection=strikeSelection,
            expiry=expiry,
            target=target,
            SL=SL,
            trailSL=trailSL,
            reEntryTg=reEntryTg,
            reEntrySL=reEntrySL,
            waitTrade=waitTrade,
            segment=segment,
            entryValidity=entryValidity,
            squareoff=squareoff,
            remark=remark,
            tag=tag,
            legID=leg_id,
            legName=legName,
            autoRollover=autoRollover,
            kwargs=kwargs,
        )
        previous = self._Legs.get(leg_id)
        leg._floor_cycle = self._latest_cycle(leg_id, previous)
        leg.initLeg()
        if previous is not None and (previous.state not in ("DONE", "NA") or previous.__dict__.get("_queued")):
            leg._settle()
        if (
            previous is not None
            and leg._snapshot is None
            and leg.state == "DONE"
            and previous.state not in ("DONE", "NA")
        ):
            self._log(f"Leg {legName or leg_id} is still {previous.state}; kept the existing leg.", "warning")
            return leg_id
        self._Legs[leg_id] = leg
        if self._LegNameDict.get(legName) is None:
            self._LegNameDict[legName] = []
        self._LegNameDict[legName].append(leg_id)
        return leg_id

    def _latest_cycle(self, leg_id, previous):
        cycles = [snapshot.get("cycle") or 0 for _, snapshot in self._leg_cycles(leg_id)]
        if previous is not None and previous._cycle:
            cycles.append(previous._cycle)
        return max(cycles, default=0)

    def add_managed_leg(
        self,
        side,
        option_type,
        quantity=None,
        lots=None,
        symbol=None,
        strike_selection=None,
        exp=None,
        target=None,
        stop_loss=None,
        trailing_stop_loss=None,
        target_reentry=None,
        stop_loss_reentry=None,
        wait_trade=None,
        segment="OPT",
        entry_validity="DAY",
        square_off="this | all | [1,3,4]",
        remark="Entrying Leg",
        tag="",
        leg_id=None,
        leg_name=None,
        auto_rollover=False,
        **kwargs,
    ):
        optional = {
            "strikeSelection": strike_selection,
            "expiry": exp,
            "target": target,
            "SL": stop_loss,
            "trailSL": trailing_stop_loss,
            "reEntryTg": target_reentry,
            "reEntrySL": stop_loss_reentry,
            "waitTrade": wait_trade,
        }
        arguments = {key: value for key, value in optional.items() if value is not None}
        arguments.update(kwargs)
        return self.addLeg(
            transactionType=side,
            optionType=option_type,
            qty=quantity,
            lots=lots,
            symbol=symbol,
            segment=segment,
            entryValidity=entry_validity,
            squareoff=square_off,
            remark=remark,
            tag=tag,
            legID=leg_id,
            legName=leg_name,
            autoRollover=auto_rollover,
            **arguments,
        )

    def squareoff_all(self, candle="current", turnOffTriggers=False, remark="SquareOff All"):
        if self._reject_order_in_new_day("squareoff_all"):
            return None
        remark = self._trim_remark(remark)
        self._sync_position_extremes()
        reply = self._leg_call("squareoff", strategy_id=self._strategy_id, remark=remark, reason="squareoff")
        for leg in list(self._Legs.values()):
            leg._mark_stopped()
        if turnOffTriggers:
            self.turnoffTriggers  # noqa: B018
        for snapshot in reply.get("legs") or []:
            self._receive(snapshot, rebuild=False)
        self._rebuild_positions()

    def square_off_all_positions(self, candle="current", turn_off_triggers=False, remark="SquareOff All"):
        return self.squareoff_all(candle=candle, turnOffTriggers=turn_off_triggers, remark=remark)

    def squareoff_legs(self, legs, remark="squaring off legs"):
        for leg_id in legs:
            if self._Legs.get(leg_id) is not None:
                self._Legs[leg_id].exitTrade(remark=remark)

    def square_off_legs_by_id(self, leg_ids, remark="squaring off legs"):
        return self.squareoff_legs(legs=leg_ids, remark=remark)

    def action_active(self, actName: str) -> bool:
        return any(
            self._Legs.get(leg) is not None and self._Legs[leg].state not in ["DONE", "NA"]
            for leg in self.actions_all[actName]["legs"]
        )

    def is_action_active(self, action_name: str) -> bool:
        return self.action_active(actName=action_name)

    def action_active_exl_WT(self, actName):
        return any(
            self._Legs.get(leg) is not None and self._Legs[leg].state not in ["DONE", "NA", "WT"]
            for leg in self.actions_all[actName]["legs"]
        )

    def is_action_active_excluding_wait_trades(self, action_name):
        return self.action_active_exl_WT(actName=action_name)
