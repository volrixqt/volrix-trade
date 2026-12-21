from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any

from ..config.hub import ARBITER_SLICE, DOWN_GRACE, HOT_STALE_SECONDS, STANDBY_MS, START_GRACE
from ..connectors.base import STREAMING
from .routes import (
    BACKUP_DOWN,
    BACKUP_UNHEARD,
    FAILBACK,
    FAILOVER,
    HOT_SILENT,
    NO_DATA,
    PRIMARY,
    SILENT,
    Route,
)
from .sources import Placement

log = logging.getLogger("volrix.stream.hub")


class ArbitrationMixin:
    def _health(self, connector, health: dict[int, tuple]) -> tuple:
        found = health.get(id(connector))
        if found is None:
            current = connector.health()
            found = health[id(connector)] = (
                current.state == STREAMING,
                current.connected_since,
                DOWN_GRACE if current.epoch else START_GRACE,
                connector,
                current.epoch,
            )
        return found

    def _serves(self, route: Route, stamp: tuple[str, int], since: float | None) -> bool:
        primary = route.item.primary
        if route.stamps.get(primary) == stamp:
            return True
        return route.seen.get(primary, 0.0) >= route.started and self.heard.get(stamp[0], 0.0) >= (
            since or 0.0
        )

    def _down(self, account_id: int, key: str, health: dict[int, tuple]) -> bool:
        connector = self.pool.connector_of(account_id, key)
        return connector is not None and not self._health(connector, health)[0]

    def _silent(self, connector, now: float, health: dict[int, tuple], opened: float) -> bool:
        stale = self.settings.stale_seconds
        up, since, _grace, _connector, _epoch = self._health(connector, health)
        if not stale or not up:
            return False
        start = max(since or 0.0, self.loaded_at, opened)
        return now - max(self.heard.get(connector.name, 0.0), start) >= stale

    async def arbitrate(self) -> None:
        if self.placement_lock.locked():
            return
        generation = self.generation
        now = self.mono()
        now_ms = self.wall_ms()
        session_cache: dict[str, float | None] = {}
        health: dict[int, tuple] = {}
        failover: dict[tuple[int, int, str, bool], list[Route]] = defaultdict(list)
        failback: dict[tuple[int, int, str], list[Route]] = defaultdict(list)
        moves: dict[int, list[Route]] = defaultdict(list)
        reconnected: list[tuple[str, int]] = []
        silent: dict[str, Any] = {}
        serving: dict[str, Any] = {}
        serving_since: dict[str, float] = {}
        seconds = self.settings.stale_seconds
        hot_seconds = getattr(self.settings, "hot_stale_seconds", HOT_STALE_SECONDS)
        cutoff = now_ms - STANDBY_MS
        for buffered in self.standby.values():
            while buffered and buffered[0][0].recv_ts < cutoff:
                buffered.popleft()
        placed = self.pool.placed
        heard = self.heard
        supported: dict[int, bool] = {}
        known: dict[int, tuple] = {}
        last_active = None
        last_opened = None
        routes = self.routes
        listed = list(routes.values())
        for begin in range(0, len(listed), ARBITER_SLICE):
            chunk = listed[begin : begin + ARBITER_SLICE]
            if begin:
                await asyncio.sleep(0)
                if self.routes is not routes or generation != self.generation:
                    return
                health.clear()
                supported.clear()
                known.clear()
                last_active = None
                chunk = [r for r in chunk if routes.get(r.item.key) is r]
            for route in chunk:
                item = route.item
                key = item.key
                primary = item.primary
                segment = route.segment
                if segment in session_cache:
                    opened = session_cache[segment]
                else:
                    start = self.sessions.opened(segment, now_ms)
                    opened = session_cache[segment] = None if start is None else now - (now_ms - start) / 1000
                in_session = opened is not None
                connector = placed.get((primary, key))
                if connector is None:
                    up, since, grace, epoch, floor = False, None, DOWN_GRACE, 0, 0.0
                else:
                    found = known.get(id(connector))
                    if found is None:
                        up, since, grace, _connector, epoch = self._health(connector, health)
                        floor = max(heard.get(connector.name, 0.0), since or 0.0)
                        found = known[id(connector)] = (up, since, grace, epoch, floor)
                    up, since, grace, epoch, floor = found
                on_backup = route.active != primary
                if on_backup or not up or route.gap_since:
                    self._watch_gap(route, up, health, now_ms, reconnected)
                problem = None
                if up and seconds and opened is not None:
                    started = route.started
                    if now - floor >= seconds and now - max(floor, started, opened) >= seconds:
                        problem = SILENT
                        silent[connector.name] = connector
                    elif (
                        route.seen.get(primary, 0.0) < started
                        and now - max(since or 0.0, started, opened) >= seconds
                    ):
                        problem = NO_DATA
                if in_session:
                    active = connector if not on_backup else placed.get((route.active, key))
                    if active is not None and (active is not last_active or opened != last_opened):
                        last_active = active
                        last_opened = opened
                        name = active.name
                        serving[name] = active
                        earliest = serving_since.get(name)
                        if earliest is None or opened < earliest:
                            serving_since[name] = opened
                if route.moving is not None:
                    if self._ready(route, health, now):
                        moves[route.moving].append(route)
                    continue
                backup = item.backup
                if backup is None:
                    continue
                ok = supported.get(backup)
                if ok is None:
                    ok = supported[backup] = self.pool.supports(backup)
                if not ok:
                    continue
                if up:
                    route.down_since = None
                elif route.down_since is None:
                    route.down_since = now
                quiet = False
                if up and in_session and problem is None and hot_seconds and now - floor >= hot_seconds:
                    latest = max(floor, route.started)
                    quiet = now - latest >= hot_seconds and route.seen.get(backup, 0.0) > latest
                if not on_backup:
                    if item.hot and self._down(item.backup, item.key, health):
                        continue
                    if not up and now - route.down_since >= grace:
                        reason = (
                            "connection down"
                            if self.pool.supports(item.primary)
                            else "no stream connector yet"
                        )
                        failover[(item.primary, item.backup, reason, False)].append(route)
                    elif problem is not None:
                        failover[
                            (item.primary, item.backup, problem.format(seconds=seconds), problem == NO_DATA)
                        ].append(route)
                    elif quiet and item.hot:
                        failover[
                            (item.primary, item.backup, HOT_SILENT.format(seconds=hot_seconds), False)
                        ].append(route)
                    continue
                stamp = (connector.name, epoch) if connector is not None else None
                if (
                    up
                    and problem is None
                    and not quiet
                    and stamp is not None
                    and self._serves(route, stamp, since)
                ):
                    if route.healthy_since is None or route.healthy_stamp != stamp:
                        route.healthy_since = now
                        route.healthy_stamp = stamp
                    if self._down(route.active, item.key, health):
                        failback[(route.active, item.primary, BACKUP_DOWN)].append(route)
                    elif (
                        route.unheard
                        and route.stamps.get(item.primary) == stamp
                        and route.seen.get(route.active, 0.0) < (route.switched_at or 0.0)
                    ):
                        failback[(route.active, item.primary, BACKUP_UNHEARD)].append(route)
                    elif now - route.healthy_since >= self.settings.stable_seconds:
                        reason = f"primary healthy for {self.settings.stable_seconds}s"
                        failback[(route.active, item.primary, reason)].append(route)
                else:
                    route.healthy_since = None
                    route.healthy_stamp = None
        async with self.placement_lock:
            if generation != self.generation:
                return
            self._reconnected(reconnected, now_ms)
            stuck: set[str] = set()
            for (primary, backup, reason, unheard), routes in failover.items():
                stuck |= await self._switch(routes, primary, backup, reason, FAILOVER, now, unheard)
            for (backup, primary, reason), routes in failback.items():
                stuck |= await self._switch(routes, backup, primary, reason, FAILBACK, now)
            self.unmovable = stuck
            for target, routes in moves.items():
                await self._moved(routes, target, now, now_ms)
            for name, connector in serving.items():
                if name not in silent and self._silent(connector, now, health, serving_since[name]):
                    silent[name] = connector
            for name, connector in silent.items():
                if now - self.restarted.get(name, float("-inf")) >= seconds:
                    self.restarted[name] = now
                    connector.restart(SILENT.format(seconds=seconds))

    async def _switch(
        self,
        routes: list[Route],
        old: int,
        new: int,
        reason: str,
        kind: str,
        now: float,
        unheard: bool = False,
    ) -> set[str]:
        placement = Placement()
        if kind == FAILOVER:
            cold = [r.item for r in routes if not r.item.hot]
            if cold:
                placement = await self.pool.assign(new, cold)
        ready = [r for r in routes if self.pool.connector_of(new, r.item.key) is not None]
        stuck = [r for r in routes if self.pool.connector_of(new, r.item.key) is None]
        if stuck:
            self._stuck(stuck, old, new, placement)
        routes = ready
        for route in routes:
            route.reason = reason if kind == FAILOVER else PRIMARY
        self._hand_over(routes, new, now, self.wall_ms())
        for route in routes:
            route.unheard = unheard
        if kind == FAILBACK:
            cold = [r.item.key for r in routes if not self._holds(r.item, old)]
            if cold:
                await self.pool.release(old, cold)
            self.counters.failbacks += len(routes)
        else:
            self.counters.failovers += len(routes)
        if routes:
            self._record(routes, old, new, reason, kind)
        return {r.item.key for r in stuck}

    def _hand_over(self, routes: list[Route], new: int, now: float, now_ms: int) -> None:
        moved: dict[str, dict[str, int]] = defaultdict(dict)
        states = self.engine.builder.states
        for route in routes:
            key = route.item.key
            state = states.get(key)
            since = state.seen_at if state is not None else 0
            route.active = new
            route.switched_at = now
            route.since_at = since
            route.since_volume = state.total if state is not None else None
            route.healthy_since = None
            route.healthy_stamp = None
            route.unheard = False
            connector = self.pool.connector_of(new, key)
            moved[connector.name][key] = since
            self._emit(self.engine.switch(key, connector.name, now_ms))
        for connection, keys in moved.items():
            self._event("switch", now_ms, connection=connection, keys=list(keys))
            self._replay_gap(connection, keys, now_ms)

    def _replay_gap(self, connection: str, keys: dict[str, int], now_ms: int) -> None:
        buffered = self.standby.get(connection)
        connector = self.pool.named.get(connection)
        if not buffered or connector is None:
            return
        gap = []
        for _ in range(len(buffered)):
            entry = buffered.popleft()
            tick, epoch, generation, settings = entry
            route = self.routes.get(tick.key)
            if (
                epoch != connector.epoch
                or settings != self.settings_gen
                or route is None
                or generation != route.generation
                or tick.recv_ts < now_ms - STANDBY_MS
            ):
                continue
            if tick.key not in keys:
                buffered.append(entry)
            elif self._accept_after_switch(tick, route, (connection, epoch), replay=True):
                gap.append(tick)
        if not gap:
            return
        gap, records = self._pack_ticks(connection, gap)
        if not gap:
            return
        self.counters.gap_ticks += len(gap)
        result = self.engine.ingest(connection, connector.epoch, gap, now_ms)
        self._emit_ticks(connection, connector.account_id, connector.epoch, records, now_ms, gap)
        self._emit(result)
        if self.engine.closing:
            self.closer.set()

    def _stuck(self, routes: list[Route], old: int, new: int, placement: Placement) -> None:
        reasons = placement.reasons() or "not subscribed on the backup"
        names = self._names(routes)
        self._notice(
            f"stream:stuck:{old}:{new}",
            f"Some instruments couldn't move to backup {self._label(new)}",
            f"{len(routes)} instrument(s) couldn't move from {self._label(old)} to {self._label(new)}: "
            f"{reasons}. {names}.",
            old,
        )

    async def run_arbiter(self, every: float = 1.0) -> None:
        while True:
            await asyncio.sleep(every)
            try:
                self.watch()
            except Exception:
                log.exception("Couldn't check the output queues")
            if not self.routes:
                continue
            try:
                await self.arbitrate()
            except Exception:
                log.exception("Source arbitration failed")
