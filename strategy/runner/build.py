from __future__ import annotations

import importlib
import os
import traceback
from collections.abc import Callable
from typing import Any

from core.marketdata.store import redis_url as default_redis_url
from core.scheduling.market_calendar import Calendar
from strategy.database.connection import connect_redis
from strategy.loading import loader
from strategy.nats.events import Events
from strategy.nats.transport import NatsLegClient
from strategy.runner.calendar import fetch_calendar
from strategy.runner.errors import StartFailed
from strategy.runner.params import resolve_params
from strategy.runner.runner import Runner


def build_runner(
    run: dict[str, Any],
    transport: Any,
    events: Events,
    squareoff: Any = None,
    should_stop: Callable[[], bool] | None = None,
    lookups: Any = None,
) -> Runner:
    from core.catalog.instrument_catalog import DayNotKept, NoInstruments

    strategy_id, run_id = str(run["strategy_id"]), str(run["run_id"])
    try:
        loaded = loader.load(run.get("code") or "", run.get("class_name"))
    except loader.LoadError as exc:
        raise StartFailed(exc.reason, exc.details) from None
    for warning in loaded.warnings:
        events.log(warning, "warning")
    params = resolve_params(run.get("params"), loaded.run_defaults)
    if not params.get("symbol"):
        raise StartFailed("Set the symbol (the underlying) this strategy trades.")
    calendar = fetch_calendar(transport, should_stop=should_stop)
    if calendar is None:
        events.log("The market calendar isn't available; using the default market hours for now.", "warning")
        calendar = Calendar()
    data_dir = os.environ.get("DATA_DIR", "data")
    sdk = importlib.import_module("strategy.sdk")
    data_module = importlib.import_module("strategy.sdk.market.data")
    earlier_days = importlib.import_module("strategy.sdk.market.earlier_days")
    listed_expiries = importlib.import_module("strategy.sdk.market.expiries")
    multi = importlib.import_module("strategy.sdk.base.multi")
    instruments = importlib.import_module("strategy.sdk.market.instruments")
    redis_client = connect_redis(default_redis_url())
    catalog = instruments.InstrumentFiles(
        data_dir, pipe=instruments.InstrumentPipe(lookups) if lookups is not None else None
    )
    history = earlier_days.Requests(transport)
    expiries = listed_expiries.CalendarExpiries(transport)

    def make(symbol: str, segment: str | None) -> Any:
        try:
            return data_module.LiveData(
                symbol,
                segment,
                params["timeframe"],
                catalog=catalog,
                calendar=calendar,
                redis=redis_client,
                data_dir=data_dir,
                history=history,
                expiries=expiries,
            )
        except (NoInstruments, DayNotKept) as exc:
            raise StartFailed(str(exc)) from None
        except (LookupError, ValueError) as exc:
            alias = multi.STOCK_ALIASES.get(symbol)
            if alias is not None:
                return make(alias, segment)
            raise StartFailed(f"{symbol}: {exc}", traceback.format_exc()) from None

    aliases = multi.STOCK_ALIASES
    params["symbol"] = aliases.get(str(params["symbol"]).strip().upper(), params["symbol"])
    params["symbols"] = list(dict.fromkeys(aliases.get(symbol, symbol) for symbol in params["symbols"]))
    if multi.is_multi(loaded.cls):
        symbols = params["symbols"] or [str(params["symbol"]).strip().upper()]
        params["symbols"] = symbols
        params["symbol"] = symbols[0]
        handlers = {
            symbol: make(symbol, params.get("segment") if index == 0 else None)
            for index, symbol in enumerate(symbols)
        }
        try:
            multi.check_underlyings(handlers)
        except multi.MultiSymbolError as exc:
            raise StartFailed(str(exc)) from None
        data = multi.DataGroup(handlers)
        strategy_data: Any = handlers
    else:
        data = make(params["symbol"], params.get("segment"))
        strategy_data = data
    if getattr(data, "kind", None) == "delta" and params.get("trading_days_by") == "dte":
        raise StartFailed(
            "Delta strategies choose trading days by all or by weekday; "
            "select the expiry on each leg instead."
        )
    legs = NatsLegClient(
        transport,
        strategy_id,
        run_id,
        lineage=(str(run.get("strategy_uid") or ""), str(run.get("created_at") or "")),
    )
    resolved_run = {**run, "params": params}
    try:
        strategy = loaded.cls(
            _data=strategy_data,
            intraday=bool(params["intraday"]),
            SLonhighLow=bool(params["sl_on_high_low"]),
            WTonPos=bool(params["wt_on_pos"]),
            legs=legs,
            run=resolved_run,
            log_sink=events.log,
            **params["extra"],
        )
    except Exception as exc:
        raise StartFailed(
            f"{loaded.class_name}() raised {type(exc).__name__}: {exc}", traceback.format_exc()
        ) from None
    strategy._log_sink = events.log
    return Runner(
        resolved_run,
        params,
        transport=transport,
        events=events,
        data=data,
        strategy=strategy,
        legs=legs,
        calendar=calendar,
        sdk=sdk,
        redis=redis_client,
        squareoff=squareoff,
    )
