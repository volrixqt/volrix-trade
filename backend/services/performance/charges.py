from __future__ import annotations

from dataclasses import dataclass
from typing import Any

CRORE = 10_000_000
GST_RATE = 0.18
SEBI_RATE = 10 / CRORE

INDIAN_RATES: dict[str, dict[str, float]] = {
    "opt": {"exchange": 3553 / CRORE, "stt_sell": 0.0015, "stt_all": 0.0, "stamp_buy": 0.00003},
    "fut": {"exchange": 183 / CRORE, "stt_sell": 0.0005, "stt_all": 0.0, "stamp_buy": 0.00002},
    "cash": {"exchange": 307 / CRORE, "stt_sell": 0.00025, "stt_all": 0.0, "stamp_buy": 0.00003},
    "delivery": {"exchange": 307 / CRORE, "stt_sell": 0.0, "stt_all": 0.001, "stamp_buy": 0.00015},
    "mcx_opt": {"exchange": 4180 / CRORE, "stt_sell": 0.0005, "stt_all": 0.0, "stamp_buy": 0.00003},
    "mcx_fut": {"exchange": 210 / CRORE, "stt_sell": 0.0001, "stt_all": 0.0, "stamp_buy": 0.00002},
}

DELTA_OPTIONS_RATE = 0.0001
DELTA_OPTIONS_PREMIUM_CAP = 0.035
DELTA_FUTURES_TAKER_RATE = 0.0005

INDIAN_MODEL = "india-2026-11-v1"
DELTA_MODEL = "delta-india-retail-2026-09-16-v1"

BROKERAGE_METHODS = ("order", "lot", "percent")
DEFAULT_BROKERAGE = {"method": "order", "rate": 20.0, "percent": 0.03}
NO_BROKERAGE = {"method": "order", "rate": 0.0, "percent": 0.0}


@dataclass(frozen=True)
class Fill:
    side: str
    price: float
    qty: float
    lots: float
    orders: int


def brokerage_plan(settings: dict[str, Any] | None, broker: str | None) -> dict[str, Any]:
    saved = (settings or {}).get("brokerage")
    base = NO_BROKERAGE if broker == "delta" else DEFAULT_BROKERAGE
    if not isinstance(saved, dict):
        return dict(base)
    method = saved.get("method") if saved.get("method") in BROKERAGE_METHODS else base["method"]
    return {
        "method": method,
        "rate": _positive(saved.get("rate"), base["rate"]),
        "percent": _positive(saved.get("percent"), base["percent"]),
    }


def _positive(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default


def category(exchange: str, segment: str | None, delivery: bool) -> str:
    kind = str(segment or "").upper()
    if exchange == "MCX_FO":
        return "mcx_opt" if kind == "OPT" else "mcx_fut"
    if kind == "OPT":
        return "opt"
    if kind == "FUT":
        return "fut"
    return "delivery" if delivery else "cash"


def _brokerage_for(fill: Fill, plan: dict[str, Any]) -> float:
    if plan["method"] == "lot":
        return plan["rate"] * abs(fill.lots)
    if plan["method"] == "percent":
        value = abs(fill.price * fill.qty) * plan["percent"] / 100
        orders = max(fill.orders, 1)
        return min(value, plan["rate"] * orders)
    return plan["rate"] * fill.orders


def brokerage_charges(entry: Fill, exit_: Fill, plan: dict[str, Any]) -> tuple[float, float]:
    fee = round(sum(_brokerage_for(fill, plan) for fill in (entry, exit_)), 2)
    return fee, round(fee * GST_RATE, 2)


def indian_charges(
    exchange: str,
    segment: str | None,
    delivery: bool,
    entry: Fill,
    exit_: Fill,
    plan: dict[str, Any],
) -> dict[str, Any]:
    kind = category(exchange, segment, delivery)
    rates = INDIAN_RATES[kind]
    fills = (entry, exit_)
    turnover = sum(abs(fill.price * fill.qty) for fill in fills)
    buy = sum(abs(fill.price * fill.qty) for fill in fills if fill.side == "buy")
    sell = sum(abs(fill.price * fill.qty) for fill in fills if fill.side == "sell")
    exchange_fee = turnover * rates["exchange"]
    sebi = turnover * SEBI_RATE
    stt = sell * rates["stt_sell"] + turnover * rates["stt_all"]
    stamp = buy * rates["stamp_buy"]
    gst = (exchange_fee + sebi) * GST_RATE
    transaction = round(stt + stamp + exchange_fee + sebi + gst, 2)
    fee, brokerage_gst = brokerage_charges(entry, exit_, plan)
    return {
        "model": INDIAN_MODEL,
        "category": kind,
        "turnover": round(turnover, 2),
        "stt": round(stt, 2),
        "stamp": round(stamp, 2),
        "exchange": round(exchange_fee, 2),
        "sebi": round(sebi, 2),
        "gst": round(gst, 2),
        "transactionCost": transaction,
        "brokerageFee": fee,
        "brokerageGst": brokerage_gst,
        "brokerage": round(fee + brokerage_gst, 2),
        "orders": entry.orders + exit_.orders,
        "entryOrders": entry.orders,
        "exitOrders": exit_.orders,
        "plan": plan,
    }


def delta_charges(
    segment: str | None,
    entry: Fill,
    exit_: Fill,
    entry_index: float | None,
    exit_index: float | None,
) -> dict[str, Any]:
    option = str(segment or "").upper() == "OPT"
    sides: dict[str, dict[str, Any]] = {}
    estimated = False
    for name, fill, index in (("entry", entry, entry_index), ("exit", exit_, exit_index)):
        qty = abs(fill.qty)
        if option:
            reference = index if index else fill.price
            estimated = estimated or not index
            fee = min(reference * qty * DELTA_OPTIONS_RATE, fill.price * qty * DELTA_OPTIONS_PREMIUM_CAP)
            rate = DELTA_OPTIONS_RATE
        else:
            reference = fill.price
            fee = reference * qty * DELTA_FUTURES_TAKER_RATE
            rate = DELTA_FUTURES_TAKER_RATE
        fee = round(fee, 8)
        gst = round(fee * GST_RATE, 8)
        sides[name] = {
            "rate": rate,
            "referencePrice": reference,
            "notional": round(reference * qty, 8),
            "tradingFee": fee,
            "gst": gst,
            "total": round(fee + gst, 8),
        }
    fee = round(sum(side["tradingFee"] for side in sides.values()), 8)
    gst = round(sum(side["gst"] for side in sides.values()), 8)
    return {
        "model": DELTA_MODEL,
        "category": "delta_opt" if option else "delta_fut",
        "liquidity": "taker",
        "estimated": estimated,
        **sides,
        "tradingFee": fee,
        "gst": gst,
        "transactionCost": round(fee + gst, 8),
        "brokerageFee": 0.0,
        "brokerageGst": 0.0,
        "brokerage": 0.0,
        "orders": entry.orders + exit_.orders,
    }
