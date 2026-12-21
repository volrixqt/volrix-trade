from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time
from typing import Any

from .market_calendar import InvalidHours, hhmm, parse_hhmm

CALENDAR_SYNC_JOB = "calendar.sync"
STREAM_UNIVERSES_JOB = "streams.universes"
INSTRUMENTS_REFRESH_JOB = "instruments.refresh"
UPDATES_CLEANUP_JOB = "updates.cleanup"
CANDLES_PERSIST_JOB = "candles.persist"
HISTORY_NSE_BSE_JOB = "history.nse_bse"
HISTORY_MCX_JOB = "history.mcx"
TRADES_NSE_BSE_JOB = "trades.nse_bse"
TRADES_MCX_JOB = "trades.mcx"
TRADES_PREOPEN_JOB = "trades.preopen"


@dataclass(frozen=True)
class ScheduledJob:
    key: str
    label: str
    default: time
    description: str


SCHEDULED_JOBS: tuple[ScheduledJob, ...] = (
    ScheduledJob(
        CALENDAR_SYNC_JOB,
        "Market calendar sync",
        time(7, 45),
        "Download holidays and special sessions from Volrix",
    ),
    ScheduledJob(
        STREAM_UNIVERSES_JOB,
        "Stock lists",
        time(8, 0),
        "Refresh the stock lists for data streaming (NIFTY 50, F&O stocks…)",
    ),
    ScheduledJob(
        INSTRUMENTS_REFRESH_JOB,
        "Instrument lists",
        time(8, 15),
        "Download the instrument master and broker symbol files",
    ),
    ScheduledJob(
        UPDATES_CLEANUP_JOB,
        "Updates cleanup",
        time(3, 0),
        "Delete updates older than 30 days",
    ),
    ScheduledJob(
        CANDLES_PERSIST_JOB,
        "Minute candles",
        time(0, 30),
        "Save yesterday's minute candles to Parquet (only when Keep minute candles is on)",
    ),
    ScheduledJob(
        HISTORY_NSE_BSE_JOB,
        "NSE & BSE history",
        time(16, 0),
        "Download the day's minute candles of the selected NSE and BSE instruments (trading days only)",
    ),
    ScheduledJob(
        HISTORY_MCX_JOB,
        "MCX history",
        time(0, 30),
        "Download the previous day's minute candles of the selected MCX instruments (trading days only)",
    ),
    ScheduledJob(
        TRADES_NSE_BSE_JOB,
        "Trade book (NSE & BSE)",
        time(15, 50),
        "Turn closed legs into trades with charges, and check them against the brokers' order books",
    ),
    ScheduledJob(
        TRADES_MCX_JOB,
        "Trade book (MCX)",
        time(23, 55),
        "Turn the evening's closed legs into trades and check them against the brokers' order books",
    ),
    ScheduledJob(
        TRADES_PREOPEN_JOB,
        "Trade book (before open)",
        time(8, 0),
        "Catch up on legs that closed after the last build, before the market opens",
    ),
)
JOB_KEYS = tuple(job.key for job in SCHEDULED_JOBS)
DEFAULT_TIMES = {job.key: job.default for job in SCHEDULED_JOBS}


def parse_job_time(value: Any) -> time:
    try:
        return parse_hhmm(value)
    except InvalidHours:
        raise ValueError("Use a 24-hour IST time like 08:15.") from None


def job_times(data: Mapping[str, Any] | None) -> dict[str, time]:
    times = dict(DEFAULT_TIMES)
    for key, value in (data or {}).items():
        if key in times:
            try:
                times[key] = parse_job_time(value)
            except ValueError:
                continue
    return times


def times_to_dict(times: Mapping[str, time]) -> dict[str, str]:
    return {key: hhmm(times[key]) for key in JOB_KEYS if key in times}
