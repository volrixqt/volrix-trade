from __future__ import annotations

import gc
import importlib

MODULES = (
    "numpy",
    "nats",
    "nats.errors",
    "strategy.database.resp",
    "strategy.sdk",
    "strategy.sdk.market.data",
    "strategy.sdk.market.earlier_days",
    "strategy.sdk.market.expiries",
    "strategy.sdk.market.instruments",
    "strategy.sdk.base.multi",
    "strategy.loading.loader",
    "strategy.loading.audit",
    "strategy.loading.guards",
    "strategy.nats.transport",
    "strategy.runner.process",
    "strategy.supervisor.sandbox",
    "core.catalog.instrument_catalog",
    "core.scheduling.market_calendar",
    "core.strategies.code_rules",
)


def warm() -> None:
    for name in MODULES:
        try:
            importlib.import_module(name)
        except Exception:
            continue
    gc.collect()
    gc.freeze()


warm()
