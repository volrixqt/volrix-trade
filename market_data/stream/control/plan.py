from __future__ import annotations

import logging
import time
from dataclasses import replace
from datetime import datetime

from core.marketdata.plan import StreamPlan
from core.scheduling.market_calendar import ALL_WEEK, IST

from ..config.control import (
    APPLY_DELAY,
    APPLY_LIMIT,
    PLAN_REFRESH,
    PLAN_RETRY,
    RECENTRE_EVERY,
    REFRESH_DELAY,
    RETRY_START,
)

log = logging.getLogger("volrix.stream")


def merge_round_the_clock(current: StreamPlan, fresh: StreamPlan) -> StreamPlan:
    kept = [i for i in current.instruments if i.segment not in ALL_WEEK]
    added = [i for i in fresh.instruments if i.segment in ALL_WEEK]
    used = {i.primary for i in kept + added} | {i.backup for i in kept + added if i.backup is not None}
    accounts = {**current.accounts, **fresh.accounts}
    return replace(
        current,
        day=fresh.day or current.day,
        instruments=kept + added,
        accounts={aid: account for aid, account in accounts.items() if aid in used},
        warnings=current.warnings,
        errors=current.errors,
        refresh_at=fresh.refresh_at,
        spots={
            **{k: v for k, v in current.spots.items() if k.partition("|")[0] not in ALL_WEEK},
            **fresh.spots,
        },
    )


class PlanMixin:
    def round_the_clock_keys(self) -> list[str]:
        if self.plan is None:
            return []
        instruments = self.plan.instruments
        cached = self.clock_keys
        if cached is None or cached[0] is not instruments or cached[1] != len(instruments):
            keys = [i.key for i in instruments if i.segment in ALL_WEEK]
            cached = self.clock_keys = (instruments, len(instruments), keys)
        return list(cached[2])

    def refresh_due(self, now: datetime) -> bool:
        if self.refresh_at is None or time.monotonic() < self.next_attempt:
            return False
        return (now - self.refresh_at).total_seconds() >= REFRESH_DELAY

    async def follow(self, now: datetime) -> None:
        opened = self.open_exchanges(now)
        if self.changes is not None and time.monotonic() >= max(self.next_attempt, self.apply_at):
            await self.apply_changes()
            return
        if opened == self.scheduled_on and not self.refresh_due(now):
            if self.replan is None and self.recentre_due():
                self.replan = "Delta strikes recentred on the index"
            if self.replan is not None and time.monotonic() >= self.delta_attempt:
                await self.recentre(opened)
            return
        before = self.scheduled_on
        closing = opened is not None and before is not None and opened < before
        if self.plan is not None and closing and not self.refresh_due(now):
            await self.reload(self.plan, opened, f"{', '.join(sorted(before - opened))} closed")
            return
        if time.monotonic() < self.next_attempt:
            return
        plan = await self.fetch_plan(quotes=True)
        if plan is None:
            self.next_attempt = time.monotonic() + RETRY_START
            return
        added = sorted((opened or frozenset()) - (before or frozenset()))
        await self.reload(plan, opened, f"{', '.join(added)} opened" if added else "expiry rolled")

    def recentre_due(self) -> bool:
        if self.plan is None or not self.round_the_clock_keys():
            return False
        return time.monotonic() - self.recentred >= RECENTRE_EVERY

    def changed(self, reason: str) -> None:
        now = time.monotonic()
        if self.changes is None:
            self.changes_since = now
        self.changes = reason
        self.apply_at = min(now + APPLY_DELAY, self.changes_since + APPLY_LIMIT)

    async def apply_changes(self) -> None:
        reason, self.changes = self.changes, None
        if self.plan is None:
            return
        fresh = await self.fetch_plan(quotes=True, keep=[i.key for i in self.plan.instruments])
        if fresh is None or self.plan is None:
            if self.changes is None:
                self.changed(reason or "selections changed")
            self.next_attempt = time.monotonic() + PLAN_RETRY
            return
        await self.reload(fresh, self.open_exchanges(datetime.now(IST)), reason or "selections changed")

    async def recentre(self, scheduled: frozenset[str] | None) -> None:
        reason, self.replan = self.replan, None
        self.recentred = time.monotonic()
        fresh = await self.fetch_plan(quotes=True, summary=False, round_the_clock=True)
        if fresh is None or self.plan is None:
            self.replan = reason
            self.delta_attempt = time.monotonic() + RETRY_START
            return
        merged = merge_round_the_clock(self.plan, fresh)
        try:
            self.refresh_at = datetime.fromisoformat(merged.refresh_at) if merged.refresh_at else None
        except ValueError:
            self.refresh_at = None
        if (
            merged.day == self.plan.day
            and merged.accounts == self.plan.accounts
            and merged.spots == self.plan.spots
            and {i.key: i for i in merged.instruments} == {i.key: i for i in self.plan.instruments}
        ):
            self.plan = merged
            return
        await self.reload(merged, scheduled, reason or "Delta contracts changed")

    async def reload(self, plan: StreamPlan, scheduled: frozenset[str] | None, reason: str) -> None:
        active = self.active(plan, scheduled)
        await self.hub.reload(active)
        self.plan = plan
        self.scheduled_on = scheduled
        if self.plan_summary is not None:
            self.plan_summary["active"] = len(active.instruments)
        log.info("Stream plan reloaded (%s): %d instruments", reason, len(active.instruments))

    def plan_due(self, now: float) -> bool:
        if self.plan_attempt is not None and now - self.plan_attempt < PLAN_RETRY:
            return False
        return self.plan_fetched is None or now - self.plan_fetched > PLAN_REFRESH
