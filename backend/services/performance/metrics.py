from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from datetime import date
from typing import Any


def cumulative_sum(values: Iterable[float]) -> Iterator[float]:
    total = correction = 0.0
    for value in values:
        value = float(value)
        updated = total + value
        if abs(total) >= abs(value):
            correction += (total - updated) + value
        else:
            correction += (value - updated) + total
        total = updated
        yield total + correction


def _mean(values: list[float]) -> float:
    return math.fsum(values) / len(values)


def _stdev(values: list[float]) -> float:
    mean = _mean(values)
    return math.sqrt(math.fsum((value - mean) ** 2 for value in values) / (len(values) - 1))


class Report:
    def __init__(
        self,
        trades: list[dict[str, Any]],
        capital: float | None = None,
        currency: str = "INR",
    ) -> None:
        self.currency = currency
        self.usd = currency == "USD"
        self.precision = 8 if self.usd else 1
        self.series_precision = 8 if self.usd else 4
        self.ratio_precision = 2
        self.annualization = 365 if self.usd else 252
        self.capital = capital
        self.trades = sorted(trades, key=lambda trade: trade["exitTime"])
        self._cache: dict[str, Any] = {}

    def _round(self, value: float | None, precision: int | None = None) -> float | None:
        if value is None or not math.isfinite(value):
            return None
        value = round(float(value), self.precision if precision is None else precision)
        return 0.0 if value == 0 else value

    def _positive_capital(self) -> float | None:
        if self.capital is None:
            return None
        capital = float(self.capital)
        return capital if math.isfinite(capital) and capital > 0 else None

    def _daily_pnl_raw(self) -> list[dict[str, Any]]:
        if "daily" not in self._cache:
            daily: dict[str, list[float]] = {}
            for trade in self.trades:
                daily.setdefault(str(trade["exitDate"]), []).append(trade["pnl"])
            rows = []
            for day in sorted(daily):
                pnl = math.fsum(daily[day])
                tolerance = math.fsum(math.ulp(float(value)) for value in daily[day])
                rows.append({"date": day, "pnl": 0.0 if abs(pnl) <= tolerance else pnl})
            self._cache["daily"] = rows
        return self._cache["daily"]

    def _daily_returns(self) -> list[float]:
        capital = self._positive_capital()
        rows = self._daily_pnl_raw()
        return [row["pnl"] / capital for row in rows] if capital else [row["pnl"] for row in rows]

    def _annual_period(self) -> float:
        if not self.trades:
            return 1.0
        dates = [trade["exitDate"] for trade in self.trades]
        return max(1.0, (max(dates) - min(dates)).days / 365.25)

    def _total_returns_raw(self) -> float:
        return math.fsum(trade["pnl"] for trade in self.trades)

    def _annual_returns(self) -> float:
        return self._total_returns_raw() / self._annual_period()

    def _drawdown_raw(self) -> list[dict[str, Any]]:
        if "drawdown" not in self._cache:
            daily = self._daily_pnl_raw()
            peak = 0.0
            rows = []
            for item, cumulative in zip(daily, cumulative_sum(row["pnl"] for row in daily), strict=True):
                peak = max(peak, cumulative)
                drawdown = cumulative - peak
                if abs(drawdown) <= 8 * math.ulp(max(abs(cumulative), abs(peak))):
                    drawdown = 0.0
                rows.append({"date": item["date"], "cumulativePnl": cumulative, "peak": peak, "drawdown": drawdown})
            self._cache["drawdown"] = rows
        return self._cache["drawdown"]

    def _max_dd(self) -> tuple[float, str | None]:
        rows = self._drawdown_raw()
        if not rows:
            return 0.0, None
        trough = min(rows, key=lambda row: row["drawdown"])
        return (trough["drawdown"], trough["date"]) if trough["drawdown"] < 0 else (0.0, None)

    def _wins(self) -> list[float]:
        return [trade["pnl"] for trade in self.trades if trade["pnl"] > 0]

    def _losses(self) -> list[float]:
        return [trade["pnl"] for trade in self.trades if trade["pnl"] < 0]

    def _consecutive(self, direction: int) -> tuple[int, float | None]:
        count = longest = 0
        amount = largest = 0.0
        for trade in self.trades:
            pnl = trade["pnl"] * direction
            if pnl > 0:
                count += 1
                amount += pnl
                longest = max(longest, count)
                largest = max(largest, amount)
            else:
                count = 0
                amount = 0.0
        return longest, self._round(largest * direction)

    def _rr_ratio_raw(self) -> float | None:
        wins, losses = self._wins(), self._losses()
        if not wins or not losses:
            return None
        return (math.fsum(wins) / len(wins)) / abs(math.fsum(losses) / len(losses))

    def _expectancy(self) -> float | None:
        daily = self._daily_pnl_raw()
        payoff = self._rr_ratio_raw()
        if not daily or payoff is None:
            return None
        rate = sum(row["pnl"] > 0 for row in daily) / len(daily)
        return self._round(rate * payoff - (1 - rate), self.ratio_precision)

    def _total_months(self) -> int:
        if not self.trades:
            return 0
        dates = [trade["exitDate"] for trade in self.trades]
        first, last = min(dates), max(dates)
        return (last.year - first.year) * 12 + last.month - first.month + 1

    def _profit_factor(self) -> float | None:
        profit = math.fsum(self._wins())
        loss = math.fsum(self._losses())
        return self._round(profit / abs(loss)) if loss else None

    def _volatility(self) -> float | None:
        if not self._positive_capital():
            return None
        returns = self._daily_returns()
        if len(returns) < 2:
            return None
        return self._round(_stdev(returns) * math.sqrt(self.annualization) * 100, self.ratio_precision)

    def _sharpe(self) -> float | None:
        if not self._positive_capital():
            return None
        returns = self._daily_returns()
        if len(returns) < 2 or max(returns) == min(returns):
            return None
        std = _stdev(returns)
        if std == 0:
            return None
        return self._round(_mean(returns) / std * math.sqrt(self.annualization), self.ratio_precision)

    def _sortino(self) -> float | None:
        if not self._positive_capital():
            return None
        returns = self._daily_returns()
        if len(returns) < 2:
            return None
        downside = math.sqrt(_mean([min(value, 0.0) ** 2 for value in returns]))
        if downside == 0:
            return None
        return self._round(_mean(returns) / downside * math.sqrt(self.annualization), self.ratio_precision)

    def _cagr(self) -> float | None:
        capital = self._positive_capital()
        if not capital:
            return None
        ending = capital + self._total_returns_raw()
        if ending < 0:
            return None
        return self._round(((ending / capital) ** (1 / self._annual_period()) - 1) * 100, self.ratio_precision)

    def _sum(self, key: str) -> float | None:
        return self._round(math.fsum(float(trade.get(key) or 0.0) for trade in self.trades))

    def _slippage_cost(self) -> float | None:
        costs = []
        for trade in self.trades:
            sign = 1 if trade.get("transactionType") == "buy" else -1
            reference_entry = trade.get("entryReference")
            reference_exit = trade.get("exitReference")
            if reference_entry is None or reference_exit is None:
                continue
            raw = sign * (reference_exit - reference_entry) * trade["qty"]
            actual = sign * (trade["exitPrice"] - trade["entryPrice"]) * trade["qty"]
            costs.append(raw - actual)
        return self._round(math.fsum(costs))

    def metrics(self) -> dict[str, Any]:
        if not self.trades:
            return {}
        max_dd, max_dd_date = self._max_dd()
        wins_no, wins_pnl = self._consecutive(1)
        loss_no, loss_pnl = self._consecutive(-1)
        daily = self._daily_pnl_raw()
        wins, losses = self._wins(), self._losses()
        trades = len(self.trades)
        capital = self._positive_capital()
        months = self._total_months()
        result: dict[str, Any] = {
            "period": f"{self.trades[0]['exitDate']} to {self.trades[-1]['exitDate']}",
            "totalTrades": trades,
            "avgTradesPerDay": self._round(trades / len(daily)) if daily else 0,
            "totalReturns": self._round(self._total_returns_raw()),
            "slippage_cost": self._slippage_cost(),
            "maxDrawdown": self._round(max_dd),
            "maxdrawdown_Date": max_dd_date,
            "returntoMaxDD": self._round(self._annual_returns() / abs(max_dd)) if max_dd else None,
            "avgProfit/trade": self._round(math.fsum(wins) / len(wins)) if wins else 0,
            "avgLoss/trade": self._round(math.fsum(losses) / len(losses)) if losses else 0,
            "winRate(trades)": self._round(100 * len(wins) / trades),
            "winRate(daily)": self._round(100 * sum(row["pnl"] > 0 for row in daily) / len(daily)) if daily else 0,
            "consecutiveWinsNo": wins_no,
            "consecutiveWinsPnl": wins_pnl,
            "consecutiveLossNo": loss_no,
            "consecutiveLossPnl": loss_pnl,
            "rrRatio": self._round(self._rr_ratio_raw()),
            "expectancy": self._expectancy(),
            "profitFactor": self._profit_factor(),
            "avgMonthly": self._round(self._total_returns_raw() / months) if months else None,
        }
        if self.capital is not None:
            result.update(
                {
                    "capital": float(self.capital),
                    "returnOnCapitalPct": self._round(self._total_returns_raw() / capital * 100, self.ratio_precision)
                    if capital
                    else None,
                    "annualReturnOnCapitalPct": self._round(self._annual_returns() / capital * 100, self.ratio_precision)
                    if capital
                    else None,
                    "maxDrawdownPct": self._round(abs(max_dd) / capital * 100, self.ratio_precision) if capital else None,
                    "annualVolatilityPct": self._volatility(),
                    "sharpeRatio": self._sharpe(),
                    "sortinoRatio": self._sortino(),
                    "calmarRatio": self._round(self._annual_returns() / abs(max_dd), self.ratio_precision)
                    if capital and max_dd
                    else None,
                    "cagrPct": self._cagr(),
                }
            )
        if any("transactionCost" in trade for trade in self.trades):
            result["transaction_cost"] = self._sum("transactionCost")
        if any("brokerage" in trade for trade in self.trades):
            result["brokerage_cost"] = self._sum("brokerage")
            result["brokerage_gst_cost"] = self._sum("brokerageGst")
        result["recoveryFactor"] = (
            self._round(self._total_returns_raw() / abs(max_dd), self.ratio_precision) if max_dd else None
        )
        periods = self.drawdown_periods()
        result["drawdownPeriods"] = periods
        result["highestDrawdownPeriod"] = periods[0] if periods else None
        if self.usd:
            result["pnlCurrency"] = "USD"
            result["annualizationDays"] = 365
        return result

    def daywise_pnl_series(self) -> list[dict[str, Any]]:
        daily = self._daily_pnl_raw()
        return [
            {"date": row["date"], "pnl": self._round(row["pnl"]), "cumulativePnl": self._round(cumulative)}
            for row, cumulative in zip(daily, cumulative_sum(row["pnl"] for row in daily), strict=True)
        ]

    def tradewise_pnl_series(self) -> list[dict[str, Any]]:
        return [
            {
                "index": index,
                "symbol": trade.get("symbol"),
                "tag": trade.get("tag"),
                "exitTime": str(trade["exitTime"]) if trade.get("exitTime") is not None else None,
                "exitDate": str(trade["exitDate"]) if trade.get("exitDate") is not None else None,
                "pnl": self._round(trade["pnl"]),
                "cumulativePnl": self._round(cumulative),
            }
            for index, (trade, cumulative) in enumerate(
                zip(self.trades, cumulative_sum(trade["pnl"] for trade in self.trades), strict=True)
            )
        ]

    def drawdown_series(self) -> list[dict[str, Any]]:
        return [
            {key: value if key == "date" else self._round(value) for key, value in row.items()}
            for row in self._drawdown_raw()
        ]

    def drawdown_periods(self) -> list[dict[str, Any]]:
        rows = self._drawdown_raw()
        counts: dict[str, int] = {}
        for trade in self.trades:
            day = str(trade["exitDate"])
            counts[day] = counts.get(day, 0) + 1
        periods = []
        loss_start = None
        for index, row in enumerate(rows):
            if row["drawdown"] < 0 and loss_start is None:
                loss_start = index
            if loss_start is None:
                continue
            recovered = row["drawdown"] == 0
            if not recovered and index != len(rows) - 1:
                continue
            start_date = date.fromisoformat(rows[max(0, loss_start - 1)]["date"])
            end_date = date.fromisoformat(row["date"])
            trough = min(rows[loss_start : index + 1], key=lambda point: point["drawdown"])
            trough_date = date.fromisoformat(trough["date"])
            periods.append(
                {
                    "startDate": str(start_date),
                    "endDate": str(end_date),
                    "drawdownDays": (end_date - start_date).days,
                    "tradingDays": index - loss_start + 1,
                    "totalTrades": sum(counts[point["date"]] for point in rows[loss_start : index + 1]),
                    "maxDrawdown": trough["drawdown"],
                    "maxDrawdownDate": str(trough_date),
                    "timeForMaxDrawdown": (trough_date - start_date).days,
                    "timeForRecovery": (end_date - trough_date).days if recovered else None,
                    "recovered": recovered,
                }
            )
            loss_start = None
        periods.sort(key=lambda period: period["maxDrawdown"])
        for period in periods:
            period["maxDrawdown"] = self._round(period["maxDrawdown"])
        return periods
