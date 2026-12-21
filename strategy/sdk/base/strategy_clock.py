from __future__ import annotations

import datetime
import traceback

from strategy.sdk.base.support import stamps_through

_ONE_MINUTE = datetime.timedelta(minutes=1)


def _ask_calendar(strategy, question, **arguments):
    return getattr(strategy._data, question)(**arguments)


class StrategyClockMixin:
    @property
    def currentDay(self):
        return self._data._currentDay

    @property
    def currentCandle(self):
        return self._data._currentCandle

    @property
    def candleTime(self):
        closes_at = self.getTimeStamp(-1) + _ONE_MINUTE
        return closes_at.time()

    @property
    def day_week(self):
        return self.currentDay.strftime("%A")

    def getTimeStamp(self, idx):
        if idx == -1:
            return self._data._currentCandle
        own = getattr(self._data, "getTimeStamp", None)
        if not callable(own):
            return _stamp_or_none(self._data, idx)
        return own(idx)

    def getTradingDay(self, idx=-1):
        if idx == -1:
            return self._data._currentDay
        day = None
        try:
            day = self._data._currentTradingDays[idx + 1]
        except Exception:
            self._log(traceback.format_exc(), "warning")
        return day

    def isHoliday(self, date=None):
        return _ask_calendar(self, "isHoliday", date=date)

    def isNextDayHoliday(self, includeWeekends=True, date=None):
        return _ask_calendar(self, "isNextDayHoliday", includeWeekends=includeWeekends, date=date)

    def getDayStartTime(self, openTime=None):
        return _ask_calendar(self, "getDayStartTime", openTime=openTime)

    def getTimeSinceDayStart(self, openTime=None):
        return _ask_calendar(self, "getTimeSinceDayStart", openTime=openTime)

    def getMinutesSinceDayStart(self, openTime=None):
        return _ask_calendar(self, "getMinutesSinceDayStart", openTime=openTime)

    def getDayEndTime(self, closeTime=None):
        return _ask_calendar(self, "getDayEndTime", closeTime=closeTime)

    def getTimeToDayEnd(self, closeTime=None):
        return _ask_calendar(self, "getTimeToDayEnd", closeTime=closeTime)

    def getMinutesToDayEnd(self, closeTime=None):
        return _ask_calendar(self, "getMinutesToDayEnd", closeTime=closeTime)

    def is_holiday(self, date=None):
        return self.isHoliday(date=date)

    def is_next_day_holiday(self, include_weekends=True, date=None):
        return self.isNextDayHoliday(includeWeekends=include_weekends, date=date)

    def day_start_time(self, open_time=None):
        return self.getDayStartTime(openTime=open_time)

    def time_since_day_start(self, open_time=None):
        return self.getTimeSinceDayStart(openTime=open_time)

    def minutes_since_day_start(self, open_time=None):
        return self.getMinutesSinceDayStart(openTime=open_time)

    def day_end_time(self, close_time=None):
        return self.getDayEndTime(closeTime=close_time)

    def time_to_day_end(self, close_time=None):
        return self.getTimeToDayEnd(closeTime=close_time)

    def minutes_to_day_end(self, close_time=None):
        return self.getMinutesToDayEnd(closeTime=close_time)


def _stamp_or_none(data, idx):
    stamps = stamps_through(data._allTimeStamps, data._currentCandle)
    try:
        return stamps[idx]
    except IndexError:
        return None
