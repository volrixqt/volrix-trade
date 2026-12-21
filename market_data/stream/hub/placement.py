from __future__ import annotations

import logging
from collections import defaultdict

from core.marketdata.plan import PlannedInstrument, StreamPlan

from ..candles.clock import minute_of
from ..config.hub import MOVE_WAIT
from .routes import GAP_PLAN, MOVE, PRIMARY, Route

log = logging.getLogger("volrix.stream.hub")


class PlacementMixin:
    async def reload(self, plan: StreamPlan) -> None:
        async with self.placement_lock:
            self.generation += 1
            await self._reload(plan)

    async def _reload(self, plan: StreamPlan) -> None:
        if self.plan is None:
            await self._load(plan)
            return
        now = self.mono()
        now_ms = self.wall_ms()
        wanted = {i.key: i for i in plan.instruments}
        routes = self.routes
        gone = [key for key in routes if key not in wanted]
        refresh = {
            aid
            for aid, account in plan.accounts.items()
            if (self.placed_oi != self.settings.open_interest and account.broker in {"fivepaisa", "nubra"})
            or self.pool.broker(aid) not in (None, account.broker)
        }
        self.placed_oi = self.settings.open_interest
        mismatched = {
            key
            for (account_id, key), connector in self.pool.placed.items()
            if key in wanted
            and connector.subscriptions.get(key) != self.pool.subscription(account_id, wanted[key])
        }
        changed = [
            item
            for key, route in routes.items()
            if (item := wanted.get(key)) is not None
            and (item != route.item or item.primary in refresh or item.backup in refresh or key in mismatched)
        ]
        fresh = [i for i in plan.instruments if i.key not in routes]
        kept = len(routes) - len(gone) - len(changed)
        self.plan = plan
        if self.greeks is not None:
            self.greeks.load(plan)
        self.engine.set_segments(plan.segments)
        self.rearm.set()
        self.pool.set_accounts(plan.accounts)
        dropped = set(gone)
        moved = {i.key for i in changed}
        was_unplaced = set(self.unplaced)
        where: dict[str, set[int]] = defaultdict(set)
        for account_id, key in self.pool.placed:
            if key in dropped or key in moved:
                where[key].add(account_id)
        release: dict[int, list[str]] = defaultdict(list)
        for key in gone:
            for account_id in where.get(key, ()):
                release[account_id].append(key)
            del routes[key]
            self.engine.switch(key, "", now_ms)
        before: dict[str, int] = {}
        active_cold = defaultdict(list)
        for item in changed:
            route = routes[item.key]
            before[item.key] = route.item.primary
            if item.contract != route.item.contract or item.tokens != route.item.tokens:
                route.generation = self.generation
            route.item = item
            route.moving = None
            needed = {item.primary, route.active}
            if item.backup is not None and item.hot:
                needed.add(item.backup)
            for account_id in where.get(item.key, ()):
                connector = self.pool.connector_of(account_id, item.key)
                subscription = self.pool.subscription(account_id, item)
                if (
                    account_id not in needed
                    or account_id in refresh
                    or connector.subscriptions.get(item.key) != subscription
                ):
                    release[account_id].append(item.key)
                    route.seen.pop(account_id, None)
                    route.stamps.pop(account_id, None)
                    route.generation = self.generation
                    if account_id == route.active == item.backup and not item.hot:
                        active_cold[account_id].append(item)
        for account_id, keys in release.items():
            await self.pool.release(account_id, keys)
        unplaced = set(self.unplaced) | set(self.hot_unplaced)
        retry = [routes[key].item for key in unplaced if key in routes and key not in moved]
        self.unplaced = []
        self.hot_unplaced = []
        for item in fresh:
            routes[item.key] = Route(item, item.primary, started=now, generation=self.generation)
        await self._place(changed + retry + fresh)
        for account_id, items in active_cold.items():
            await self.pool.assign(account_id, items)
        missing = set(self.unplaced) | set(self.hot_unplaced)
        if missing:
            blocked = {wanted[k].primary for k in self.unplaced} | {
                wanted[k].backup for k in self.hot_unplaced
            }
            outgoing = defaultdict(list)
            for item in changed:
                route = routes[item.key]
                if (
                    item.key in missing
                    and route.active in blocked
                    and not self._holds(item, route.active)
                    and self._target(route, before[item.key]) is not None
                ):
                    outgoing[route.active].append(item.key)
            if outgoing:
                for account_id, keys in outgoing.items():
                    await self.pool.release(account_id, keys)
                self.unplaced = []
                self.hot_unplaced = []
                await self._place([wanted[k] for k in missing])
        await self._move(changed, before, where, now)
        backfill = [i.key for i in fresh] + [i.key for i in changed + retry if i.key in was_unplaced]
        self._gap(GAP_PLAN, backfill, max(minute_of(now_ms), self.engine.builder.closed_before), now_ms)
        self._event(
            "reload",
            now_ms,
            added=len(fresh),
            changed=len(changed),
            removed=gone,
            segments=sorted(plan.segments),
        )
        log.info(
            "Plan reloaded: %d kept, %d changed, %d added, %d removed",
            kept,
            len(changed),
            len(fresh),
            len(gone),
        )

    @staticmethod
    def _target(route: Route, primary: int) -> int | None:
        item = route.item
        if route.active == item.primary:
            return None
        if route.active == primary:
            return item.primary
        if route.active == item.backup:
            return None
        return item.primary if item.primary != primary or item.backup is None else item.backup

    async def _move(
        self,
        changed: list[PlannedInstrument],
        before: dict[str, int],
        where: dict[str, set[int]],
        now: float,
    ) -> None:
        cold: dict[int, list[PlannedInstrument]] = defaultdict(list)
        targets: list[tuple[Route, int]] = []
        for item in changed:
            route = self.routes[item.key]
            target = self._target(route, before[item.key])
            if target is None:
                continue
            if target == item.backup and not item.hot:
                cold[target].append(item)
            targets.append((route, target))
        for account_id, items in cold.items():
            await self.pool.assign(account_id, items)
        now_ms = self.wall_ms()
        at_once: dict[int, list[Route]] = defaultdict(list)
        for route, target in targets:
            key = route.item.key
            if self.pool.connector_of(target, key) is None:
                continue
            if target in where.get(key, ()) or self.pool.connector_of(route.active, key) is None:
                at_once[target].append(route)
            else:
                route.moving = target
                route.moving_since = now
        for target, routes in at_once.items():
            await self._moved(routes, target, now, now_ms)

    @staticmethod
    def _holds(item: PlannedInstrument, account_id: int) -> bool:
        return account_id == item.primary or (item.hot and account_id == item.backup)

    def _ready(self, route: Route, health: dict[int, tuple], now: float) -> bool:
        key = route.item.key
        target = self.pool.connector_of(route.moving, key)
        if target is None:
            route.moving = None
            return False
        if route.seen.get(route.moving, 0.0) >= route.moving_since:
            return True
        current = self.pool.connector_of(route.active, key)
        if current is None or not self._health(current, health)[0]:
            return True
        return now - route.moving_since >= MOVE_WAIT and self._health(target, health)[0]

    async def _moved(self, routes: list[Route], target: int, now: float, now_ms: int) -> None:
        old: dict[int, list[Route]] = defaultdict(list)
        for route in routes:
            old[route.active].append(route)
            if target == route.item.primary:
                route.reason = PRIMARY
            route.started = min(now, route.seen.get(target, route.moving_since or now))
            route.moving = None
            route.moving_since = 0.0
            route.down_since = None
        self._hand_over(routes, target, now, now_ms)
        for account_id, moved in old.items():
            spare = [r.item.key for r in moved if not self._holds(r.item, account_id)]
            if spare:
                await self.pool.release(account_id, spare)
            self._record(moved, account_id, target, "selection changed", MOVE)
        self.counters.moves += len(routes)

    async def _place(self, instruments: list[PlannedInstrument]) -> None:
        primaries: dict[int, list[PlannedInstrument]] = defaultdict(list)
        hot: dict[int, list[PlannedInstrument]] = defaultdict(list)
        for item in instruments:
            primaries[item.primary].append(item)
            if item.backup is not None and item.hot:
                hot[item.backup].append(item)
        for account_id, items in primaries.items():
            placement = await self.pool.assign(account_id, items)
            self.unplaced += placement.missing
            if placement.missing:
                log.warning(
                    "%s: %s left out (%s)",
                    self._label(account_id),
                    len(placement.missing),
                    placement.reasons(),
                )
        for account_id, items in hot.items():
            placement = await self.pool.assign(account_id, items)
            if placement.missing:
                self.hot_unplaced += placement.missing
                self._notice(
                    f"stream:hot:{account_id}",
                    f"Hot backup {self._label(account_id)} is missing instruments",
                    f"{len(placement.missing)} hot backup instrument(s) aren't subscribed on "
                    f"{self._label(account_id)} ({placement.reasons()}); they stay on their primary if it fails.",
                    account_id,
                )
