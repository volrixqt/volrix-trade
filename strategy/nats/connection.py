from __future__ import annotations

import asyncio
import logging
import signal
from pathlib import Path

from core.messaging.messaging import CALENDAR_UPDATED, STRATEGY_EVENT, STRATEGY_RPC, nats_url
from core.security import credentials
from core.system.process import answer, figure
from strategy.config.settings import max_rss_mb, set_strategy_env
from strategy.database.variables import continuation_ender
from strategy.nats.handlers import StrategyService
from strategy.nats.legs import leg_squareoff
from strategy.nats.publisher import Publisher
from strategy.supervisor.process import SpawnFactory
from strategy.supervisor.supervisor import Supervisor

log = logging.getLogger("volrix.strategy")

HEARTBEAT = Path("/tmp/strategy-heartbeat")

POLL_EVERY = 0.5


def beat(supervisor: Supervisor) -> None:
    HEARTBEAT.touch()
    supervisor.poll()


async def _connect(url: str):
    import nats

    options = credentials.nats_options()
    delay = 1.0
    while True:
        try:
            return await nats.connect(
                url,
                name="strategy",
                connect_timeout=5,
                max_reconnect_attempts=-1,
                reconnect_time_wait=2,
                **options,
            )
        except Exception as exc:
            log.warning(
                "NATS not reachable at %s (%s); retrying", credentials.public_url(url), credentials.reason(exc)
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


async def run(stop: asyncio.Event) -> None:
    url = nats_url()
    if not url:
        raise SystemExit("NATS_URL is empty; the strategy service needs NATS.")
    credentials.check()
    nc = await _connect(url)
    js = nc.jetstream()
    publisher = Publisher(asyncio.get_running_loop(), js)
    supervisor = Supervisor(
        SpawnFactory(),
        publisher,
        publisher.alert,
        max_rss=max_rss_mb(),
        squareoff_legs=leg_squareoff(nc, asyncio.get_running_loop()),
        end_continuation=continuation_ender(),
    )
    service = StrategyService(nc, supervisor)
    publishing = asyncio.create_task(publisher.run(), name="publish")
    await nc.subscribe(STRATEGY_RPC, cb=service.handle)
    await answer(nc, "strategy", lambda: [figure("running", supervisor.running_count())])
    await nc.subscribe(STRATEGY_EVENT.format(strategy_id="*"), cb=service.on_event)
    await nc.subscribe(CALENDAR_UPDATED, cb=service.on_calendar)
    resuming = asyncio.create_task(service.resume_desired(stop), name="resume")
    log.info("Strategy service up (memory limit %.0f MB per strategy)", supervisor.max_rss)
    try:
        while not stop.is_set():
            await asyncio.to_thread(beat, supervisor)
            try:
                await asyncio.wait_for(stop.wait(), POLL_EVERY)
            except TimeoutError:
                pass
    finally:
        resuming.cancel()
        log.info(
            "Stopping %d strategy process(es); their legs stay with the leg handler", len(supervisor.children)
        )
        await asyncio.to_thread(supervisor.stop_all)
        await publisher.drain()
        publishing.cancel()
        try:
            await asyncio.wait_for(nc.drain(), 3)
        except Exception:
            pass


def main() -> None:
    set_strategy_env()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    async def _main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await run(stop)

    asyncio.run(_main())
