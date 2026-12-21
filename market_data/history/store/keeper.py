from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.marketdata.plan_inputs import PlanInputs
from core.scheduling.market_calendar import Calendar

from ..backfill.plan import BackfillPlanMixin
from ..config.store import memory_from_env, store_dir, threads_from_env
from ..database.store import HistoryStore
from ..greeks.store import GreeksStoreMixin
from ..nats.inputs import InputsMixin
from ..nats.reads import Parts, ReadsServerMixin
from ..plan.build import PlanMixin
from ..reads.summary import Summaries
from ..reads.views import ViewsMixin
from .ingest import IngestMixin
from .jobs import Jobs
from .store import StoreMixin
from .trim import Trimmer


class Keeper(
    StoreMixin,
    IngestMixin,
    PlanMixin,
    BackfillPlanMixin,
    GreeksStoreMixin,
    ViewsMixin,
    InputsMixin,
    ReadsServerMixin,
):
    def __init__(
        self,
        nc,
        spool: Path | str,
        redis: Any = None,
        folder: Path | str | None = None,
        memory_limit: str | None = None,
        threads: int | None = None,
        calendar: Callable[[], Calendar] = Calendar,
        refill: Callable[[], Any] | None = None,
    ) -> None:
        self.nc = nc
        self.spool = Path(spool)
        self.redis = redis
        self.store = HistoryStore(
            Path(folder) if folder is not None else store_dir(),
            memory_limit or memory_from_env(),
            threads or threads_from_env(),
        )
        self.calendar = calendar
        self.refill = refill
        self.jobs = Jobs()
        self.trimmer = Trimmer()
        self.summaries = Summaries()
        self.parts = Parts()
        self.inputs: PlanInputs | None = None
        self.inputs_stale = False
        self.run_since: float | None = None
        self._tried = 0.0
        self._lock = asyncio.Lock()
