from __future__ import annotations

import math
from collections import Counter
from datetime import date
from typing import Any

from ...models import StrategyTrade
from .metrics import Report, cumulative_sum

WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
TAX_KEYS = ("stt", "stamp", "exchange", "sebi", "gst", "tradingFee")
BROKERAGE_KEYS = ("brokerageFee", "brokerageGst")
CHARGE_KEYS = TAX_KEYS + BROKERAGE_KEYS


def _part(row: StrategyTrade, keys: frozenset[str] | tuple[str, ...]) -> float:
    charges = row.charges or {}
    return math.fsum(float(charges.get(key) or 0.0) for key in keys)


def factor_for(row: StrategyTrade, currency: str, rate: float) -> float:
    return rate if row.currency == "USD" and currency == "INR" else 1.0


def as_report_trade(
    row: StrategyTrade, basis: str, factor: float = 1.0, exclude: frozenset[str] = frozenset()
) -> dict[str, Any]:
    entry_reference = row.entry_reference if row.entry_reference is not None else row.entry_price
    exit_reference = row.exit_reference if row.exit_reference is not None else row.exit_price
    trade: dict[str, Any] = {
        "symbol": row.display or row.symbol,
        "tag": row.leg_name,
        "transactionType": row.side,
        "entryTime": row.entry_at,
        "exitTime": row.exit_at,
        "entryDate": row.entry_date,
        "exitDate": row.exit_date,
        "entryPrice": row.entry_price * factor,
        "exitPrice": row.exit_price * factor,
        "entryReference": entry_reference * factor,
        "exitReference": exit_reference * factor,
        "qty": row.qty,
        "lots": row.lots,
        "pnl": row.gross_pnl * factor,
    }
    if basis == "net":
        taxes = _part(row, exclude.intersection(TAX_KEYS))
        fee = _part(row, exclude.intersection(BROKERAGE_KEYS))
        gst = float((row.charges or {}).get("brokerageGst") or 0.0) if "brokerageGst" in exclude else 0.0
        trade["pnl"] = (row.net_pnl + taxes + fee) * factor
        trade["transactionCost"] = (row.transaction_cost - taxes) * factor
        trade["brokerage"] = (row.brokerage - fee) * factor
        trade["brokerageGst"] = (row.brokerage_gst - gst) * factor
    return trade


def _round(value: float | None, digits: int) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    value = round(value, digits)
    return 0.0 if value == 0 else value


def _max_drawdown(values: list[float]) -> float:
    peak = 0.0
    worst = 0.0
    for cumulative in cumulative_sum(values):
        peak = max(peak, cumulative)
        worst = min(worst, cumulative - peak)
    return worst


def calendar_tables(daily: list[dict[str, Any]], capital: float | None, digits: int) -> dict[str, Any]:
    months: dict[tuple[int, int], list[float]] = {}
    years: dict[int, list[tuple[str, float]]] = {}
    weekdays: dict[int, list[float]] = {}
    for row in daily:
        day = date.fromisoformat(row["date"])
        months.setdefault((day.year, day.month), []).append(row["pnl"])
        years.setdefault(day.year, []).append((row["date"], row["pnl"]))
        weekdays.setdefault(day.weekday(), []).append(row["pnl"])

    def pct(value: float) -> float | None:
        return _round(value / capital * 100, 2) if capital else None

    monthly = [
        {"year": year, "month": month, "pnl": _round(math.fsum(values), digits), "returnPct": pct(math.fsum(values)), "days": len(values)}
        for (year, month), values in sorted(months.items())
    ]
    yearly = []
    for year, rows in sorted(years.items()):
        values = [pnl for _, pnl in rows]
        total = math.fsum(values)
        drawdown = _max_drawdown(values)
        wins = sum(value > 0 for value in values)
        losses = sum(value < 0 for value in values)
        yearly.append(
            {
                "year": year,
                "pnl": _round(total, digits),
                "returnPct": pct(total),
                "maxDrawdown": _round(drawdown, digits),
                "maxDrawdownPct": _round(abs(drawdown) / capital * 100, 2) if capital else None,
                "winDays": wins,
                "lossDays": losses,
                "winRate": _round(100 * wins / len(values), 1) if values else None,
            }
        )
    weekday = [
        {
            "weekday": WEEKDAYS[index],
            "pnl": _round(math.fsum(values), digits),
            "days": len(values),
            "winDays": sum(value > 0 for value in values),
            "avg": _round(math.fsum(values) / len(values), digits),
        }
        for index, values in sorted(weekdays.items())
    ]
    return {"monthly": monthly, "yearly": yearly, "weekday": weekday}


def day_extremes(daily: list[dict[str, Any]], digits: int) -> dict[str, Any]:
    if not daily:
        return {}
    best = max(daily, key=lambda row: row["pnl"])
    worst = min(daily, key=lambda row: row["pnl"])
    wins = [row["pnl"] for row in daily if row["pnl"] > 0]
    losses = [row["pnl"] for row in daily if row["pnl"] < 0]
    return {
        "bestDay": {"date": best["date"], "pnl": best["pnl"]},
        "worstDay": {"date": worst["date"], "pnl": worst["pnl"]},
        "avgProfitableDay": _round(math.fsum(wins) / len(wins), digits) if wins else None,
        "avgLosingDay": _round(math.fsum(losses) / len(losses), digits) if losses else None,
        "profitableDays": len(wins),
        "losingDays": len(losses),
        "activeDays": len(daily),
    }


def charges_summary(
    rows: list[StrategyTrade],
    digits: int,
    factors: list[float] | None = None,
    exclude: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    keys = CHARGE_KEYS
    factors = factors or [1.0] * len(rows)
    pairs = list(zip(rows, factors, strict=True))
    totals = {
        key: _round(math.fsum(float((row.charges or {}).get(key) or 0.0) * factor for row, factor in pairs), digits)
        for key in keys
    }
    gross = math.fsum(row.gross_pnl * factor for row, factor in pairs)
    charges = math.fsum((row.transaction_cost + row.brokerage) * factor for row, factor in pairs)
    removed = math.fsum(_part(row, exclude) * factor for row, factor in pairs)
    net = math.fsum(row.net_pnl * factor for row, factor in pairs)
    return {
        "gross": _round(gross, digits),
        "charges": _round(charges - removed, digits),
        "net": _round(net + removed, digits),
        "actualCharges": _round(charges, digits),
        "actualNet": _round(net, digits),
        "excluded": sorted(exclude),
        "excludedAmount": _round(removed, digits),
        "transactionCost": _round(math.fsum(row.transaction_cost * factor for row, factor in pairs), digits),
        "brokerage": _round(math.fsum(row.brokerage * factor for row, factor in pairs), digits),
        "orders": sum(row.orders for row in rows),
        "chargesPctOfGross": _round(charges / abs(gross) * 100, 2) if gross else None,
        "estimated": any((row.charges or {}).get("estimated") for row in rows),
        "breakdown": totals,
    }


GROUPS = ("account", "strategy", "pair")


def _group_key(row: StrategyTrade, group: str) -> tuple[int, ...]:
    if group == "account":
        return (row.account_id,)
    if group == "strategy":
        return (row.strategy_id,)
    return (row.account_id, row.strategy_id)


def contributions(
    rows: list[StrategyTrade],
    trades: list[dict[str, Any]],
    factors: list[float],
    currency: str,
    groups: tuple[str, ...],
    exclude: frozenset[str],
    names: dict[str, dict[int, str]],
) -> dict[str, list[dict[str, Any]]]:
    digits = 8 if currency == "USD" else 2
    total = math.fsum(trade["pnl"] for trade in trades)
    out: dict[str, list[dict[str, Any]]] = {}
    for group in groups:
        buckets: dict[tuple[int, ...], list[int]] = {}
        for index, row in enumerate(rows):
            buckets.setdefault(_group_key(row, group), []).append(index)
        items = []
        for key, indexes in buckets.items():
            members = [rows[index] for index in indexes]
            member_trades = [trades[index] for index in indexes]
            member_factors = [factors[index] for index in indexes]
            report = Report(member_trades, currency=currency)
            metrics = report.metrics()
            pnl = math.fsum(trade["pnl"] for trade in member_trades)
            charges = charges_summary(members, digits, member_factors, exclude)
            first = members[0]
            items.append(
                {
                    "key": "-".join(str(part) for part in key),
                    "account_id": first.account_id if group in ("account", "pair") else None,
                    "account": names["accounts"].get(first.account_id) if group in ("account", "pair") else None,
                    "strategy_id": first.strategy_id if group in ("strategy", "pair") else None,
                    "strategy": (names["strategies"].get(first.strategy_id) or first.strategy_name)
                    if group in ("strategy", "pair")
                    else None,
                    "trades": len(members),
                    "pnl": _round(pnl, digits),
                    "gross": charges["gross"],
                    "charges": charges["charges"],
                    "share": _round(pnl / abs(total) * 100, 1) if total else None,
                    "winRate": metrics.get("winRate(trades)"),
                    "profitFactor": metrics.get("profitFactor"),
                    "maxDrawdown": metrics.get("maxDrawdown"),
                    "lastExit": str(max(trade["exitDate"] for trade in member_trades)),
                }
            )
        items.sort(key=lambda item: item["pnl"] or 0.0, reverse=True)
        out[group] = items
    return out


def build_report(
    rows: list[StrategyTrade],
    currency: str,
    basis: str,
    capital: float | None,
    rate: float = 1.0,
    exclude: frozenset[str] = frozenset(),
    groups: tuple[str, ...] = (),
    names: dict[str, dict[int, str]] | None = None,
) -> dict[str, Any]:
    exclude = frozenset(key for key in exclude if key in CHARGE_KEYS) if basis == "net" else frozenset()
    factors = [factor_for(row, currency, rate) for row in rows]
    trades = [as_report_trade(row, basis, factor, exclude) for row, factor in zip(rows, factors, strict=True)]
    report = Report(trades, capital=capital, currency=currency)
    digits = 8 if currency == "USD" else 2
    shown = report.precision
    daily = report.daywise_pnl_series()
    raw_daily = [{"date": row["date"], "pnl": row["pnl"]} for row in report._daily_pnl_raw()]
    positive_capital = capital if capital and capital > 0 else None
    recon = Counter(row.recon_status for row in rows)
    return {
        "metrics": report.metrics(),
        "daywisePnl": daily,
        "tradewisePnl": report.tradewise_pnl_series(),
        "drawdown": {"series": report.drawdown_series(), "drawdownPeriods": report.drawdown_periods()},
        "days": day_extremes([{"date": row["date"], "pnl": _round(row["pnl"], shown)} for row in raw_daily], shown),
        "charges": charges_summary(rows, digits, factors, exclude),
        "recon": dict(recon),
        "contributions": contributions(
            rows, trades, factors, currency, groups, exclude, names or {"accounts": {}, "strategies": {}}
        ),
        **calendar_tables(raw_daily, positive_capital, shown),
    }
