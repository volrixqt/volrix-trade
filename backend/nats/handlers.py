from __future__ import annotations

import logging
from datetime import date

from core.catalog.instruments import PRIMARY
from core.messaging.messaging import decode

from ..config.settings import settings
from ..services.instruments.refresh import (
    AlreadyRunning,
    Refresher,
    is_fresh,
    retriable,
    source_dates,
    stale_sources,
    today_ist,
)

log = logging.getLogger("volrix.jobs")

RETRY_DELAY = 10 * 60
MAX_DELIVERIES = 3


def due_day(payload: dict) -> date:
    today = today_ist()
    try:
        due = date.fromisoformat(str(payload.get("due_for")))
    except ValueError:
        return today
    return min(due, today)


def _delivered(message) -> int:
    try:
        return int(message.metadata.num_delivered or 1)
    except (AttributeError, TypeError, ValueError):
        return 1


async def handle_refresh(runner: Refresher, message) -> None:
    payload = decode(message.data)
    only_if_stale = bool(payload.get("only_if_stale"))
    delivered = _delivered(message)
    if runner.running:
        await runner.wait_idle()
        only_if_stale = True
    sources = await runner.plan()
    day = due_day(payload)
    if only_if_stale or delivered > 1:
        dates = await source_dates(sources)
        if only_if_stale and is_fresh(settings.data_dir, day, sources[1:], dates):
            log.info("Instrument files are already up to date (%s)", payload.get("reason", "job"))
            await message.ack()
            return
        sources = stale_sources(settings.data_dir, day, sources, dates)
        if not sources:
            log.info("Instrument files caught up before this run (%s)", payload.get("reason", "job"))
            await message.ack()
            return
        if delivered > 1:
            log.info("Retrying the instrument lists that failed: %s", ", ".join(sources))
        else:
            log.info("Refreshing the stale instrument lists: %s", ", ".join(sources))
    try:
        task = runner.start(sources)
    except AlreadyRunning:
        await message.nak(delay=30)
        return
    results = await task
    failed = [source for source, result in results.items() if retriable(result)]
    if failed and delivered < MAX_DELIVERIES:
        which = "Instrument refresh" if PRIMARY in failed else "Instrument lists for " + ", ".join(failed)
        log.warning("%s failed; trying again in %s minutes", which, RETRY_DELAY // 60)
        await message.nak(delay=RETRY_DELAY)
    else:
        await message.ack()
