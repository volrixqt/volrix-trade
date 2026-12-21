from __future__ import annotations

from dataclasses import dataclass, field

from core.marketdata.plan import PlannedInstrument
from core.marketdata.ticks import Tick

from ..candles.rules import trade_time
from ..config.candles import CARRY_WAIT_MS

SILENT = "connection silent for {seconds}s"
HOT_SILENT = "connection silent for {seconds}s while the backup ticks"
NO_DATA = "no data for {seconds}s since connecting"
BACKUP_DOWN = "backup connection down"
BACKUP_UNHEARD = "the primary sends it now and the backup never did"
GAP_START = "start"
GAP_PLAN = "plan"
GAP_RECONNECT = "reconnect"
PRIMARY = "primary"
FAILOVER = "failover"
FAILBACK = "failback"
MOVE = "move"


@dataclass(slots=True)
class Route:
    item: PlannedInstrument
    active: int
    reason: str = PRIMARY
    started: float = 0.0
    switched_at: float | None = None
    since_at: int = 0
    since_volume: int | None = None
    generation: int = 0
    seen: dict[int, float] = field(default_factory=dict)
    stamps: dict[int, tuple[str, int]] = field(default_factory=dict)
    down_since: float | None = None
    healthy_since: float | None = None
    healthy_stamp: tuple[str, int] | None = None
    gap_since: int = 0
    moving: int | None = None
    moving_since: float = 0.0
    unheard: bool = False
    segment: str = ""

    def __post_init__(self) -> None:
        if not self.segment:
            self.segment = self.item.segment

    @property
    def on_backup(self) -> bool:
        return self.active != self.item.primary


@dataclass
class HubCounters:
    batches: int = 0
    ticks: int = 0
    accepted: int = 0
    inactive: int = 0
    unknown: int = 0
    stale: int = 0
    failovers: int = 0
    failbacks: int = 0
    moves: int = 0
    gap_ticks: int = 0
    bad_ticks: int = 0
    exchange_events: int = 0
    closes_by_crossing: int = 0
    closes_by_fallback: int = 0
    closes_by_clock: int = 0
    watched: int = 0


def _newer(tick: Tick, route: Route, replay: bool = False) -> bool:
    at = trade_time(tick)
    if at < route.since_at:
        return False
    volume = tick.volume
    if tick.key.startswith("DELTA_FO:"):
        return at > route.since_at or bool(tick.ltq)
    if tick.oi_only:
        return True
    if replay and volume is not None and route.since_volume is not None and volume <= route.since_volume:
        return False
    if at == route.since_at and (
        volume is None or route.since_volume is not None and volume <= route.since_volume
    ):
        return False
    elif (
        volume is not None
        and route.since_volume is not None
        and volume < route.since_volume
        and volume * 2 >= route.since_volume
        and (replay or at - route.since_at <= CARRY_WAIT_MS)
    ):
        return False
    route.since_at = at
    route.since_volume = volume
    return True
