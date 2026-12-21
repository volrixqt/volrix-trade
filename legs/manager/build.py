from __future__ import annotations

import copy
from datetime import datetime
from typing import Any

from core.marketdata.ticks import split_key
from core.trading import leverage as leverage_rules
from core.trading.orders import CASH_SEGMENTS, PRODUCTS

from ..models.errors import LegError
from ..models.leg import Leg
from ..models.states import CURRENCIES
from ..models.values import iso_ms, spec_value, symbol_value, usd_key, whole
from . import risk


class BuildMixin:
    def _build(self, data: dict[str, Any]) -> Leg:
        strategy_id = str(data.get("strategy_id") or "").strip()
        if not strategy_id:
            raise LegError("The leg has no strategy_id.")
        leg_id = str(data.get("leg_id") or "").strip()
        if not leg_id:
            raise LegError("The leg has no leg_id.")
        instrument = str(data.get("instrument") or "").strip().upper()
        try:
            split_key(instrument)
        except ValueError:
            raise LegError(f"{instrument or 'The instrument'} isn't an instrument key.") from None
        underlying = str(data.get("underlying") or "").strip().upper() or None
        if underlying:
            try:
                split_key(underlying)
            except ValueError:
                raise LegError(f"{underlying} isn't an instrument key.") from None
        side = str(data.get("side") or "").strip().lower()
        if side not in ("buy", "sell"):
            raise LegError("side must be buy or sell.")
        lots = whole(data.get("lots"), "lots")
        currency = self._currency(data.get("currency"), instrument)
        if currency == "INR":
            lot_size = whole(data.get("lot_size") if data.get("lot_size") is not None else 1, "lot_size")
        else:
            lot_size = self._coin_size(data.get("lot_size"))
        expiry_at = self._expiry_at(data.get("expiry_at"))
        tick_size = risk.number(data.get("tick_size")) if data.get("tick_size") is not None else 0.05
        if tick_size is None or tick_size <= 0:
            raise LegError("tick_size must be a positive number.")
        check = str(data.get("check") or "tick")
        if check not in ("tick", "close"):
            raise LegError("check must be tick or close.")
        execution = self._execution(data.get("execution"), instrument)
        leg = Leg(
            uid=self.new_uid(),
            strategy_id=strategy_id,
            leg_id=leg_id,
            instrument=instrument,
            side=side,
            lots=lots,
            lot_size=lot_size,
            execution=execution,
            tick_size=tick_size,
            check=check,
            underlying=underlying,
            currency=currency,
            expiry_at=expiry_at,
        )
        for name in (
            "run_id",
            "strategy_name",
            "name",
            "symbol",
            "display",
            "segment",
            "option_type",
            "expiry",
            "tag",
        ):
            value = data.get(name)
            setattr(leg, name, None if value is None else str(value))
        leg.tag = leg.tag or ""
        leg.strategy_uid = str(data.get("strategy_uid") or "")[:64]
        leg.strike = data.get("strike")
        leg.remark = str(data.get("remark") or "Entrying Leg")
        leg.squareoff = copy.deepcopy(data.get("squareoff") if data.get("squareoff") is not None else "this")
        leg.auto_rollover = bool(data.get("auto_rollover"))
        leg.strike_selection = spec_value(data.get("strike_selection"))
        leg.expiry_spec = spec_value(data.get("expiry_spec"))
        leg.init_symbol = symbol_value(data.get("init_symbol"))
        for name in ("expiry_exit_at_ms", "session_exit_at_ms", "stop_until_ms"):
            value = data.get(name)
            if value is not None:
                value = whole(value, name, 0)
            setattr(leg, name, value)
        if leg.gtc:
            leg.stop_until_ms = None
        leg.sl = copy.deepcopy(risk.check_sl(data.get("sl")))
        leg.target = copy.deepcopy(risk.check_target(data.get("target")))
        leg.trail = copy.deepcopy(risk.check_trail(data.get("trail")))
        leg.wait = copy.deepcopy(risk.check_wait(data.get("wait")))
        for name in ("reentry_sl", "reentry_tg"):
            value = data.get(name)
            setattr(leg, name, copy.deepcopy(value) if isinstance(value, dict) else {"isReEntry": False})
        now = iso_ms(self.clock())
        leg.created_at = now
        leg.updated_at = now
        return leg

    def _currency(self, value: Any, instrument: str) -> str:
        expected = "USD" if usd_key(instrument) else "INR"
        if value is None or value == "":
            return expected
        currency = str(value).strip().upper()
        if currency not in CURRENCIES:
            raise LegError("currency must be INR or USD.")
        if currency != expected:
            where = "Delta Exchange legs are" if expected == "USD" else "Legs on Indian exchanges are"
            raise LegError(f"{where} priced in {expected}, not {currency}.")
        return currency

    def _coin_size(self, value: Any) -> float | int:
        number = risk.number(value)
        if number is None or number <= 0:
            raise LegError("lot_size must be a positive number: the contract value in coins.")
        return int(number) if number.is_integer() else number

    def _expiry_at(self, value: Any) -> str | None:
        if value is None or value == "":
            return None
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            raise LegError("expiry_at must be an ISO 8601 time with its offset.") from None
        if parsed.tzinfo is None:
            raise LegError("expiry_at must be an ISO 8601 time with its offset.")
        return text

    def _execution(self, data: Any, instrument: str) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise LegError("The leg has no execution settings.")
        mode = str(data.get("mode") or "live").lower()
        if mode not in ("paper", "live"):
            raise LegError("execution.mode must be paper or live.")
        accounts = data.get("accounts")
        if not isinstance(accounts, list) or not accounts:
            raise LegError("The leg has no accounts to trade in.")
        clean = []
        seen = set()
        for item in accounts:
            if not isinstance(item, dict):
                raise LegError("Each account needs an account_id and a multiplier.")
            account_id = whole(item.get("account_id"), "account_id")
            multiplier = whole(
                item.get("multiplier") if item.get("multiplier") is not None else 1, "multiplier"
            )
            if account_id in seen:
                raise LegError(f"Account {account_id} is listed twice.")
            seen.add(account_id)
            try:
                leverage = leverage_rules.parse(item.get("leverage"))
            except leverage_rules.LeverageInvalid as exc:
                raise LegError(f"Account {account_id} leverage: {exc.message}") from None
            if leverage is not None and not usd_key(instrument):
                raise LegError(f"Account {account_id}: leverage is for live Delta Exchange accounts only.")
            entry = {key: value for key, value in item.items() if key != "leverage"}
            entry.update(account_id=account_id, multiplier=multiplier)
            if leverage is not None:
                entry["leverage"] = leverage_rules.text(leverage)
            clean.append(entry)
        product = str(data.get("product") or "").upper()
        if product not in PRODUCTS or usd_key(instrument):
            product = "DELIVERY" if instrument.split(":")[0] in CASH_SEGMENTS else "CARRYFORWARD"
        if "leverage" in data:
            raise LegError("execution.leverage isn't accepted; set leverage on the strategy's account link.")
        return {
            **copy.deepcopy(data),
            "mode": mode,
            "product": product,
            "accounts": clean,
            "entry_order": risk.check_style(data.get("entry_order"), "entry"),
            "exit_order": risk.check_style(data.get("exit_order"), "exit"),
            "sl_order": risk.check_sl_order(data.get("sl_order")),
            "levels_from": risk.check_levels_from(data.get("levels_from")),
        }
