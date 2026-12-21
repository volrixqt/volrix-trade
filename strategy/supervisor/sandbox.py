from __future__ import annotations

import logging
from typing import Any

from strategy.runner.process import run_strategy

log = logging.getLogger("volrix.strategy")

PREIMPORTS = (
    "numpy",
    "nats",
    "strategy.database.resp",
    "strategy.sdk",
    "strategy.sdk.market.data",
    "strategy.sdk.market.earlier_days",
    "strategy.sdk.market.expiries",
    "strategy.sdk.market.instruments",
    "strategy.sdk.base.multi",
    "core.catalog.instrument_catalog",
)


def sandbox_process(strategy_id: str) -> None:
    import importlib
    import os

    from core.security import credentials
    from strategy.config.settings import SANDBOX_ENV
    from strategy.loading import audit, guards
    from strategy.nats import transport

    for name, value in SANDBOX_ENV.items():
        os.environ.setdefault(name, value)
    for name in PREIMPORTS:
        try:
            importlib.import_module(name)
        except Exception:
            log.warning("Couldn't import %s before the sandbox started", name)
    transport.restrict_subjects(strategy_id)
    guards.block_pandas_eval()
    credentials.check()
    audit.install()


def run_sandboxed(run: dict[str, Any], squareoff: Any = None, instruments: Any = None) -> None:
    sandbox_process(str(run["strategy_id"]))
    run_strategy(run, squareoff, instruments)
