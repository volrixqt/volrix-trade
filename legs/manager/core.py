from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import Any

from core.scheduling.market_calendar import Calendar
from core.trading.position_check import DEFAULTS as POSITION_CHECK
from core.trading.position_check import PositionCheck

from ..models.leg import Leg
from ..models.limit import AccountLimit
from ..models.values import iso_ms
from .accounts import AccountsMixin
from .build import BuildMixin
from .day_pnl import DayPnlMixin
from .entries import EntryMixin
from .exits import ExitMixin
from .hedges import HedgesMixin
from .levels import LevelsMixin
from .limits import LimitsMixin
from .modifies import ModifyMixin
from .order_events import OrderEventsMixin
from .orders import OrdersMixin
from .positions import PositionsMixin
from .prices import PricesMixin
from .publishing import PublishingMixin
from .recovery import RecoveryMixin
from .registry import RegistryMixin
from .rpc import RpcMixin
from .stop_exits import StopExitsMixin
from .stops import StopOrdersMixin
from .timers import TimersMixin

Publish = Callable[[str, dict[str, Any], str | None], None]
Clock = Callable[[], int]


def wall_ms() -> int:
    return time.time_ns() // 1_000_000


class LegManager(
    PricesMixin,
    PositionsMixin,
    RegistryMixin,
    PublishingMixin,
    RecoveryMixin,
    RpcMixin,
    BuildMixin,
    EntryMixin,
    HedgesMixin,
    ExitMixin,
    LevelsMixin,
    ModifyMixin,
    OrdersMixin,
    OrderEventsMixin,
    TimersMixin,
    StopOrdersMixin,
    StopExitsMixin,
    AccountsMixin,
    LimitsMixin,
    DayPnlMixin,
):
    def __init__(
        self,
        *,
        publish: Publish,
        clock: Clock | None = None,
        new_uid: Callable[[], str] | None = None,
        on_forget: Callable[[str], None] | None = None,
        on_limit: Callable[[dict[str, Any]], None] | None = None,
    ):
        self.publish = publish
        self.on_forget = on_forget
        self.on_limit = on_limit
        self.clock = clock or wall_ms
        self.new_uid = new_uid or (lambda: uuid.uuid4().hex[:10])
        self.legs: dict[str, Leg] = {}
        self.latest: dict[tuple[str, str], str] = {}
        self.prices: dict[str, tuple[float, int]] = {}
        self.marks: dict[str, float] = {}
        self.mark_over: dict[str, float] = {}
        self.saved_marks: dict[str, float] = {}
        self.open_marks: dict[str, tuple[float, int]] = {}
        # Per contract: the price before the current one, when the current one first came, and since when it is known.
        self.mark_firsts: dict[str, tuple[float | None, int, int]] = {}
        self.shut_ms: dict[str, int] = {}
        self.closes_day: str | None = None
        self.day_closes: dict[str, tuple[float, bool]] = {}
        self.close_waits: dict[str, tuple[int, float | None]] = {}
        self.limits: dict[int, AccountLimit] = {}
        self.closes: dict[str, tuple[float, int]] = {}
        self.quotes: dict[str, tuple[float | None, float | None, int]] = {}
        self.tick_watch: dict[str, dict[str, Leg]] = {}
        self.bar_watch: dict[str, dict[str, Leg]] = {}
        self.spot_watch: dict[str, dict[str, Leg]] = {}
        self.replies: dict[str, tuple[int, dict[str, Any]]] = {}
        self.outbox: list[tuple[str, dict[str, Any], str]] = []
        self.entering: set[str] | None = None
        self.held: list[tuple[Leg, str, str]] = []
        self.hedge_waits: dict[str, tuple[str, int, tuple[str, ...], int]] = {}
        self.deferred: list[tuple[Leg, str, str, int, str | None]] = []
        self.intents = 0
        self.unmanaged: set[str] = set()
        self.unknown: set[str] = set()
        self.engine_orders: set[str] = set()
        self.account_stops: list[tuple[str, int, bool, str, str]] = []
        self.ticks = 0
        self.bars = 0
        self.last_tick_ms: int | None = None
        self.tick_at: dict[str, int] = {}
        self.closed_at: dict[str, int] = {}
        self.calendar = Calendar()
        self.calendar_ready = True
        self.calendar_since_ms = self.clock()
        self.price_checked_ms = 0
        self.position_moved: dict[tuple[int, str], int] = {}
        self.position_reads: dict[tuple[int, str], int] = {}
        self.position_check: PositionCheck = POSITION_CHECK
        self.position_failures: dict[int, int] = {}
        self.position_blind: dict[int, int] = {}
        self.started_ms = self.clock()
        self.started_at = iso_ms(self.started_ms)
        self.orphans_checked_ms = self.started_ms
        self.orphan_due: set[int] = set()
        self.orphans: set[tuple[int, str]] = set()
        self.forgot_at = 0
        self.stop_until: dict[str, int] = {}
        self.foreign_noted: set[tuple[str, str]] = set()
        self.ops = {
            "ping": self._op_ping,
            "add": self._op_add,
            "add_many": self._op_add_many,
            "sync": self._op_sync,
            "exit": self._op_exit,
            "partial_exit": self._op_partial_exit,
            "modify": self._op_modify,
            "trail_ref": self._op_trail_ref,
            "set_risk": self._op_set_risk,
            "stop_reentry": self._op_stop_reentry,
            "reenter": self._op_reenter,
            "end": self._op_end,
            "account_exit": self._op_account_exit,
            "account_retry": self._op_account_retry,
            "account_flat": self._op_account_flat,
            "squareoff": self._op_squareoff,
            "archive": self._op_archive,
            "forget": self._op_forget,
            "stops": self._op_stops,
            "account_stop": self._op_account_stop,
            "stop_account": self._op_stop_account,
            "day_starts": self._op_day_starts,
            "limits_sync": self._op_limits_sync,
            "limits_status": self._op_limits_status,
            "limits_closes": self._op_limits_closes,
            "limits_set": self._op_limits_set,
            "limits_resume": self._op_limits_resume,
        }
