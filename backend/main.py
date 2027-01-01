import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from brokers import BROKERS
from core.marketdata import store as candle_store
from core.security import credentials
from core.streams import stock_fo_names
from core.telemetry.measure import measured

from .api import (
    accounts,
    auth,
    book,
    contract_overrides,
    funds,
    guide,
    network,
    oauth,
    orders,
    position_check,
    reconcile,
    schedules,
    sessions,
    software,
    static_ips,
    strategy_controls,
    strategy_schedule,
    telegram,
    test_orders,
    tokens,
    two_factor,
    updates,
)
from .api.accounts_bulk import router as accounts_bulk_router
from .api.calendar import router as calendar_router
from .api.calendar_days import router as calendar_days_router
from .api.docs import router as docs_router
from .api.domain import internal_router as caddy_router
from .api.domain import router as domain_router
from .api.history import candles_router as history_candles_router
from .api.history import router as history_router
from .api.instruments import router as instruments_router
from .api.kill_switch import router as kill_switch_router
from .api.monitor import accounts_router as monitor_accounts_router
from .api.monitor import router as monitor_router
from .api.performance import router as performance_router
from .api.pnl import router as pnl_router
from .api.strategies import legs_router
from .api.strategies import router as strategies_router
from .api.stream_live import router as live_router
from .api.stream_live import settings_router as market_data_router
from .api.streams import router as streams_router
from .api.system import router as system_router
from .api.telemetry import router as telemetry_router
from .api.ticker import router as ticker_router
from .api.volrix import router as volrix_router
from .config.settings import settings
from .database.session import Db, SessionLocal, engine, read_engine
from .exceptions import errors
from .mcp.server import router as mcp_router
from .middleware.body_limit import BodyLimit
from .middleware.headers import SecurityHeaders
from .middleware.origin import SameOrigin
from .middleware.software import SoftwareMaintenance
from .nats import consumers
from .nats import orders as orders_module
from .nats.connection import Messaging
from .services.access.crypto import Vault
from .services.accounts import account_limits, accounts_paper, accounts_sessions, renewal
from .services.accounts import static_ips as static_ips_module
from .services.calendar.sync import CalendarSync, VolrixCalendar
from .services.domain import address as domain_address
from .services.domain import domain as domain_service
from .services.instruments.instrument_discovery import catalogs, drop_idle_catalogs
from .services.instruments.refresh import DELTA, Refresher, follow_delta
from .services.strategies import mtm as strategy_mtm
from .services.strategies import store as strategy_store
from .services.strategies import strategy_controls as strategy_controls_module
from .services.strategies import strategy_schedule as strategy_schedule_module
from .services.streams.universes import Universes
from .services.system import software as software_service
from .services.system import unsigned
from .services.system.releases import CURRENT
from .services.system.stall import StallWatch
from .services.system.storage import ensure_mounted_dirs
from .services.telegram import bot as telegram_module
from .services.telemetry import installs
from .services.telemetry import service as telemetry
from .services.trading import paper
from .services.volrix.relay import ChatRelay

_log = logging.getLogger("volrix")
if not _log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
    _log.addHandler(_handler)
    _log.setLevel(logging.INFO)
    _log.propagate = False


@asynccontextmanager
async def lifespan(app: FastAPI):
    credentials.check()
    stall = StallWatch()
    stall_beat = asyncio.create_task(stall.heartbeat(), name="stall-heartbeat")
    stall.start()
    app.state.vault = Vault(settings.encryption_key)
    ensure_mounted_dirs(settings.data_dir)
    app.state.brokers = {name: measured(broker(), name) for name, broker in BROKERS.items()}
    app.state.routed_brokers = {}
    app.state.login_locks = {}
    app.state.messaging = Messaging()
    app.state.instruments = Refresher(
        settings.data_dir,
        settings.instrument_urls,
        settings.instrument_retention_days,
        publish=app.state.messaging.publish,
        headers=lambda sources: accounts_sessions.instrument_headers(app, sources),
    )
    app.state.universes = Universes(
        settings.universe_urls,
        lambda: stock_fo_names(catalogs.get()),
        publish=app.state.messaging.publish,
    )
    app.state.quote_pacers = {}
    app.state.calendar_sync = CalendarSync(
        VolrixCalendar(settings.calendar_url), publish=app.state.messaging.publish
    )
    redis_url = candle_store.redis_url()
    app.state.redis = candle_store.connect(redis_url) if redis_url else None
    app.state.paper = paper.PaperExchange(app)
    async with SessionLocal() as db:
        await domain_address.load(db)
        await domain_service.announce_address(db)
        await accounts_paper.ensure_paper_account(app, db)
        renewed = await accounts_paper.keep_paper_sessions(app, db)
        await db.commit()
    for account_id in renewed:
        await accounts_sessions.account_changed(app, account_id)
    try:
        async with SessionLocal() as db:
            await strategy_schedule_module.mirror_all(app.state.redis, db)
            await strategy_controls_module.mirror_all(app.state.redis, db)
    except Exception:
        logging.getLogger("volrix.strategies").exception("Couldn't mirror the strategy calendar to Redis")
    await unsigned.announce()
    consumer = asyncio.create_task(consumers.run(app), name="jobs")
    order_events = asyncio.create_task(orders_module.run(app), name="order-events")
    strategy_events = asyncio.create_task(strategy_store.run(app), name="strategy-events")
    limits_sync = asyncio.create_task(account_limits.run(app), name="account-limits")
    paper_broker = asyncio.create_task(paper.run(app), name="paper-broker")
    delta_products_task = asyncio.create_task(
        follow_delta(
            app.state.instruments, settings.instrument_urls.get(DELTA), settings.delta_products_every
        ),
        name="delta-products",
    )
    pnl_recorder = asyncio.create_task(strategy_mtm.run(app), name="strategy-pnl")
    session_renewal = asyncio.create_task(renewal.run(app), name="session-renewal")
    idle_catalogs = asyncio.create_task(drop_idle_catalogs(), name="catalogs-idle")
    unreceived_orders = asyncio.create_task(orders_module.settle(app), name="unreceived-orders")
    telegram_sender, telegram_bot = telegram_module.start(app)
    usage_statistics = telemetry.start(app)
    install_count = installs.start(app)
    app.state.chat_relay = ChatRelay(app, version=app.version)
    try:
        await app.state.chat_relay.start()
    except Exception:
        logging.getLogger("volrix.chat").exception("Couldn't start Volrix chat access")
    updater = asyncio.create_task(software_service.watch(app), name="software-updates")
    yield
    updater.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await updater
    await app.state.chat_relay.close()
    for task in (
        consumer,
        order_events,
        strategy_events,
        limits_sync,
        paper_broker,
        delta_products_task,
        pnl_recorder,
        session_renewal,
        idle_catalogs,
        unreceived_orders,
        telegram_sender,
        telegram_bot,
        usage_statistics,
        install_count,
    ):
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    await app.state.messaging.close()
    if app.state.redis is not None:
        await app.state.redis.aclose()
    await engine.dispose()
    await read_engine.dispose()
    stall.stop()
    stall_beat.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await stall_beat


app = FastAPI(
    title="Volrix Trade",
    version=(software_service.VERSION or CURRENT).removeprefix("v"),
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)
errors.install(app)
static_ips_module.install(app)
app.state.software_writes = 0
app.state.upgrade_until = 0
app.add_middleware(SoftwareMaintenance)
app.add_middleware(SameOrigin)
app.add_middleware(BodyLimit, default=settings.max_body_bytes)
app.add_middleware(SecurityHeaders)
if settings.api_docs:
    app.include_router(docs_router)
app.include_router(auth.router)
app.include_router(two_factor.router)
app.include_router(sessions.router)
app.include_router(tokens.router)
app.include_router(oauth.router)
app.include_router(oauth.public_router)
app.include_router(guide.router)
app.include_router(accounts_bulk_router)
app.include_router(accounts.router)
app.include_router(test_orders.router)
app.include_router(funds.router)
app.include_router(funds.settings_router)
app.include_router(book.router)
app.include_router(reconcile.router)
app.include_router(orders.router)
app.include_router(network.router)
app.include_router(domain_router)
app.include_router(caddy_router)
app.include_router(static_ips.router)
app.include_router(contract_overrides.router)
app.include_router(instruments_router)
app.include_router(live_router)
app.include_router(streams_router)
app.include_router(market_data_router)
app.include_router(history_router)
app.include_router(history_candles_router)
app.include_router(updates.router)
app.include_router(telegram.router)
app.include_router(calendar_router)
app.include_router(calendar_days_router)
app.include_router(schedules.router)
app.include_router(strategy_schedule.router)
app.include_router(strategy_controls.router)
app.include_router(position_check.router)
app.include_router(telemetry_router)
app.include_router(monitor_router)
app.include_router(monitor_accounts_router)
app.include_router(kill_switch_router)
app.include_router(mcp_router)
app.include_router(strategies_router)
app.include_router(volrix_router)
app.include_router(legs_router)
app.include_router(system_router)
app.include_router(software.router)
app.include_router(pnl_router)
app.include_router(performance_router)
app.include_router(ticker_router)


@app.get("/api/health")
async def health(db: Db) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ok"}
