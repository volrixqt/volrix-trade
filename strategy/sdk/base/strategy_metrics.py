from __future__ import annotations

from strategy.sdk.base.strategy_common import QUARTERLY_RESULTS


class StrategyMetricsMixin:
    def getATMIVData(
        self,
        timeframe=1,
        expiry_type="monthly",
        expiry_number=0,
        startTime=None,
        endTime=None,
        candleCount=None,
    ):
        return self._data.option_history().read(
            "iv",
            timeframe=timeframe,
            expiry_type=expiry_type,
            expiry_number=expiry_number,
            startTime=startTime,
            endTime=endTime,
            candleCount=candleCount,
        )

    def getIVPData(
        self,
        length=252,
        timeframe=1,
        expiry_type="monthly",
        expiry_number=0,
        startTime=None,
        endTime=None,
        candleCount=None,
    ):
        return self._data.option_history().read(
            "ivp",
            length=length,
            timeframe=timeframe,
            expiry_type=expiry_type,
            expiry_number=expiry_number,
            startTime=startTime,
            endTime=endTime,
            candleCount=candleCount,
        )

    def getPCRData(
        self,
        field="oi",
        timeframe=1,
        expiry_type="monthly",
        expiry_number=0,
        startTime=None,
        endTime=None,
        candleCount=None,
    ):
        return self._data.option_history().read(
            "pcr",
            field=field,
            timeframe=timeframe,
            expiry_type=expiry_type,
            expiry_number=expiry_number,
            startTime=startTime,
            endTime=endTime,
            candleCount=candleCount,
        )

    def _results_scope(self, underlying):
        from strategy.sdk.market import results

        data = self._data
        if getattr(data, "kind", None) != "stock":
            raise ValueError(QUARTERLY_RESULTS)
        if underlying is not None and str(underlying).strip().upper() != self.symbolName:
            raise ValueError(f"underlying={underlying!r} is not this strategy's stock {self.symbolName!r}")
        source = getattr(data, "_results_source", None)
        if source is None:
            source = data._results_source = results.Results()
        sessions = getattr(data, "_results_sessions", None)
        if sessions is None or sessions[0] != data._currentDay:
            sessions = data._results_sessions = (
                data._currentDay,
                results.SessionCalendar(data.allTradingDays),
            )
        return results, source.events(self.symbolName, data._currentDay), sessions[1]

    def next_quarterly_results(self, known_only=True, underlying=None):
        results, events, sessions = self._results_scope(underlying)
        return results.next_results(events, self.currentCandle, sessions, known_only=known_only)

    def last_quarterly_results(self, underlying=None):
        results, events, sessions = self._results_scope(underlying)
        return results.last_results(events, self.currentCandle, sessions)

    def days_to_quarterly_results(self, kind="trading", known_only=True, underlying=None):
        event = self.next_quarterly_results(known_only=known_only, underlying=underlying)
        if event is None:
            return None
        results, _, sessions = self._results_scope(underlying)
        return results.day_count(kind, sessions, self.currentDay, event["date"])

    def days_since_quarterly_results(self, kind="trading", underlying=None):
        event = self.last_quarterly_results(underlying=underlying)
        if event is None:
            return None
        results, _, sessions = self._results_scope(underlying)
        return results.day_count(kind, sessions, event["date"], self.currentDay)
