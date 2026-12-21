from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import UTC, datetime
from typing import Any

from brokers.shared.history import HISTORY, PUBLIC_HISTORY
from core.catalog.delta_products import DeltaProducts
from core.marketdata.history import HistoryPlan, WorkItem
from core.marketdata.plan import PlanAccount
from core.marketdata.plan_inputs import Source
from core.marketdata.wanted import trading_days, wanted_instruments
from core.scheduling.market_calendar import IST

from ..config.store import INPUTS_PATIENCE
from ..database.files import catalog, delta_products, listed_with_previous
from ..database.store import HistoryStore
from ..nats.inputs import InputsUnavailable
from . import daily as dailies
from .plan import (
    PUBLIC_SOURCES,
    Outcome,
    _sample,
    broker_tokens,
    delta_details,
    expired_futures,
    future_horizons,
    greek_spots,
    launch_days,
    plan_items,
    prepare_spool,
    summarise,
    tracked_series,
)

log = logging.getLogger("volrix.history")


class PlanMixin:
    async def build_plan(self, reason: str) -> dict[str, Any]:
        reason = str(reason or "manual")[:80]
        store = None
        with self.jobs.track("plan", reason) as job:
            store = await self.ready()
            if store is None:
                reply = {"ok": False, "error": "The history store isn't open."}
            else:
                try:
                    reply = await self.build(store, reason)
                except InputsUnavailable as exc:
                    reply = {"ok": False, "error": str(exc)}
            job.update(
                {k: reply.get(k) for k in ("items", "daily", "wanted", "expired_deleted") if k in reply}
                if reply.get("ok")
                else {"error": reply.get("error")}
            )
        if reply.get("ok"):
            log.info(
                "History plan (%s): %s wanted, %s item(s), %s daily item(s) in %.1f s",
                reason,
                reply.get("wanted"),
                reply.get("items"),
                reply.get("daily"),
                job["seconds"],
            )
        else:
            log.info("History plan (%s): %s", reason, reply.get("error"))
        if reply.get("ok") and reply.get("file"):
            self.run_started()
        if reply.get("ok") and not reply.get("file"):
            self.schedule_trim(store, "up to date")
        return reply

    async def build(self, store: HistoryStore, reason: str) -> dict[str, Any]:
        try:
            listed = await asyncio.to_thread(catalog)
        except Exception:
            return {"ok": False, "error": "Instrument lists haven't been downloaded yet."}
        inputs = await self.fetch_inputs(INPUTS_PATIENCE)
        spool = self.spool
        await asyncio.to_thread(prepare_spool, spool)
        now = datetime.now(UTC)
        settings = inputs.settings
        calendar = self.calendar_of(inputs)
        products: DeltaProducts | None = await asyncio.to_thread(delta_products)
        order = [s for s in inputs.sources if s.broker not in PUBLIC_HISTORY]
        active = list(order)
        warnings = [
            f"{s.label} isn't logged in; it's used as soon as it logs in." for s in order if not s.logged_in
        ]

        def work() -> tuple[Outcome, int, list[str], tuple[int, int], list[WorkItem]]:
            days = trading_days(calendar, listed.day, now)
            today = now.astimezone(IST).date()
            wanted, always_on, problems = wanted_instruments(
                listed, inputs.selections, inputs.universes, days, settings.greeks, products
            )
            for broker, (number, label) in PUBLIC_SOURCES.items():
                if any(broker in i.brokers for i in wanted):
                    active.append(Source(number, broker, label, True))
            brokers = list(dict.fromkeys(s.broker for s in active))
            stored = store.stored()
            outcome = plan_items(
                wanted,
                always_on,
                stored,
                calendar,
                settings,
                now,
                days,
                brokers,
                future_horizons(listed),
                listed_with_previous(listed, expired_futures(stored, days, today)),
                launch_days(products),
            )
            outcome.items, outcome.metas = delta_details(outcome, products)
            archived = store.archive(outcome.archived)
            store.delete(outcome.expired + outcome.replaced)
            store.upsert(outcome.metas)
            store.set_greek_spots(greek_spots(listed, outcome.metas))
            if settings.history and brokers:
                store.track_series(today, tracked_series(wanted, days))
            entries = dailies.daily_entries(wanted, dailies.index_names(listed))
            store.set_daily(entries)
            by_key = {i.key: i for i in wanted}
            daily_brokers = [b for b in brokers if HISTORY[b].daily_days]
            daily, unlisted = dailies.daily_items(
                entries,
                store.daily_through(),
                calendar,
                now,
                lambda key: broker_tokens(by_key[key], daily_brokers),
            )
            if unlisted:
                problems.append(
                    f"{len(unlisted)} instrument(s) have no daily candles from any account to download from "
                    f"({_sample(unlisted)})."
                )
            return outcome, len(outcome.metas), problems, archived, daily

        outcome, wanted, problems, archived, daily = await asyncio.to_thread(work)
        if outcome.expired or outcome.replaced or outcome.archived:
            log.info(
                "History: deleted %d expired and %d replaced contracts; archived %d futures (%d candles)",
                len(outcome.expired),
                len(outcome.replaced),
                archived[0],
                archived[1],
            )
        reply = summarise(outcome, settings, active, warnings + problems, wanted, len(daily))
        if not reply["ok"] or not settings.history or not (outcome.items or daily):
            return reply
        plan = HistoryPlan(
            id=secrets.token_hex(6),
            built_at=now.isoformat(timespec="seconds"),
            reason=reason,
            open_interest=settings.open_interest,
            split=settings.history_split,
            accounts=[PlanAccount(s.id, s.broker, s.label) for s in active],
            items=outcome.items,
            warnings=reply["warnings"],
            daily=daily,
        )
        name = f"plan-{plan.id}.json.gz"
        await asyncio.to_thread(plan.write, spool / name)
        return {**reply, "id": plan.id, "file": name}
