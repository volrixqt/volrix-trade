from __future__ import annotations

from . import messaging as m

BACKEND = "backend"
ENGINE = "engine"
LEGS = "legs"
SCHEDULER = "scheduler"
STREAM = "stream"
HISTORY = "history"
STRATEGY = "strategy"
SERVICES = (BACKEND, ENGINE, LEGS, SCHEDULER, STREAM, HISTORY, STRATEGY)

INBOX = "_INBOX_{service}"
LEG_STATE_BUCKET = "LEG_STATE"
LEG_STATE_STREAM = f"KV_{LEG_STATE_BUCKET}"
LEG_STATE_KEYS = f"$KV.{LEG_STATE_BUCKET}.>"


def each(template: str) -> str:
    return template.format(account_id="*", op="*", service="*", strategy_id="*", exchange="*", segment="*")


ORDER_COMMANDS = (each(m.ORDER_INTENT), each(m.ORDER_CANCEL), each(m.ORDER_MODIFY))
PROCESS = m.SYSTEM_PROCESS.format(service="{service}")

PUBLISH: dict[str, tuple[str, ...]] = {
    BACKEND: (
        m.ACCOUNTS_UPDATED,
        m.CALENDAR_UPDATED,
        m.HISTORY_UPDATED,
        m.INSTRUMENTS_UPDATED,
        m.SETTINGS_UPDATED,
        m.STREAMS_UPDATED,
        m.ASSIGNMENT_CHANGED,
        m.ENGINE_BOOK,
        m.GREEKS_STATUS,
        m.HISTORY_CONTROL,
        m.HISTORY_STATUS,
        m.HISTORY_READ,
        m.HISTORY_READ_PART,
        m.HISTORY_DELETE,
        m.LEGS_PRICES,
        m.LEGS_RPC,
        m.LEGS_STATUS,
        m.SCHEDULER_STATUS,
        m.STRATEGY_RPC,
        m.STREAM_CONTROL,
        m.STREAM_INSTRUMENTS,
        m.STREAM_STATUS,
        m.STREAM_WATCH,
        each(m.SYSTEM_PROCESS),
        m.TELEMETRY_COLLECT,
        *ORDER_COMMANDS,
    ),
    ENGINE: (
        m.ACCOUNT_ACCESS,
        m.OPEN_ORDERS,
        m.LEGS_PRICES,
        each(m.PAPER),
        each(m.ORDER_EVENT),
        m.UPDATES_NEW,
    ),
    LEGS: (
        m.LEGS_OPEN,
        m.CALENDAR_SNAPSHOT,
        m.POSITION_CHECK_SETTINGS,
        m.ENGINE_BOOK,
        m.STRATEGY_ASSIGNMENT,
        *ORDER_COMMANDS,
        each(m.LEG_EVENT),
        m.UPDATES_NEW,
        LEG_STATE_KEYS,
    ),
    SCHEDULER: (
        m.CALENDAR_SNAPSHOT,
        m.LOGIN_SCHEDULES,
        m.SCHEDULE_SETTINGS,
        m.INSTRUMENTS_REFRESH,
        m.AUTO_LOGIN,
        m.UPDATES_CLEANUP,
        m.STREAM_UNIVERSES_REFRESH,
        m.CALENDAR_SYNC,
        m.CANDLES_PERSIST,
        m.HISTORY_SYNC,
        m.TRADES_BUILD,
    ),
    STREAM: (
        m.ACCOUNT_ACCESS,
        m.CALENDAR_SNAPSHOT,
        m.MARKET_DATA_SETTINGS,
        m.STREAM_PLAN,
        "md.>",
        m.UPDATES_NEW,
        m.HISTORY_BACKFILL,
    ),
    HISTORY: (
        m.ACCOUNT_ACCESS,
        m.CALENDAR_SNAPSHOT,
        m.HISTORY_INPUTS,
        m.HISTORY_FINISHED,
        m.HISTORY_BACKFILL_FINISHED,
        m.HISTORY_BACKFILLED,
    ),
    STRATEGY: (
        m.LEGS_RPC,
        m.HISTORY_CANDLES,
        m.HISTORY_CONTINUOUS,
        m.HISTORY_DAILY,
        m.CALENDAR_SNAPSHOT,
        m.CALENDAR_EXPIRIES,
        m.STRATEGIES_DESIRED,
        each(m.STRATEGY_EVENT),
        m.UPDATES_NEW,
    ),
}

SUBSCRIBE: dict[str, tuple[str, ...]] = {
    BACKEND: (
        m.ACCOUNT_ACCESS,
        m.OPEN_ORDERS,
        m.LOGIN_SCHEDULES,
        m.SCHEDULE_SETTINGS,
        m.POSITION_CHECK_SETTINGS,
        m.MARKET_DATA_SETTINGS,
        m.CALENDAR_SNAPSHOT,
        m.CALENDAR_EXPIRIES,
        m.STREAM_PLAN,
        m.HISTORY_INPUTS,
        m.HISTORY_FINISHED,
        m.HISTORY_BACKFILL_FINISHED,
        m.LEGS_OPEN,
        m.STRATEGIES_DESIRED,
        m.STRATEGY_ASSIGNMENT,
        each(m.PAPER),
        m.CALENDAR_UPDATED,
        m.MD_WATCH,
    ),
    ENGINE: (
        m.ACCOUNTS_UPDATED,
        m.INSTRUMENTS_UPDATED,
        m.ENGINE_BOOK,
        PROCESS,
        m.TELEMETRY_COLLECT,
    ),
    LEGS: (
        "md.tick.>",
        "md.bar.>",
        m.LEGS_RPC,
        m.LEGS_STATUS,
        m.LEGS_PRICES,
        m.CALENDAR_UPDATED,
        m.SETTINGS_UPDATED,
        m.ASSIGNMENT_CHANGED,
        PROCESS,
        m.TELEMETRY_COLLECT,
    ),
    SCHEDULER: (
        m.ACCOUNTS_UPDATED,
        m.CALENDAR_UPDATED,
        m.SETTINGS_UPDATED,
        m.SCHEDULER_STATUS,
        PROCESS,
        m.TELEMETRY_COLLECT,
    ),
    STREAM: (
        m.STREAM_STATUS,
        m.STREAM_CONTROL,
        m.STREAM_INSTRUMENTS,
        m.STREAM_WATCH,
        m.GREEKS_STATUS,
        m.CALENDAR_UPDATED,
        m.SETTINGS_UPDATED,
        m.INSTRUMENTS_UPDATED,
        m.ACCOUNTS_UPDATED,
        m.STREAMS_UPDATED,
        m.HISTORY_BACKFILLED,
        PROCESS,
        m.TELEMETRY_COLLECT,
    ),
    HISTORY: (
        m.HISTORY_STATUS,
        m.HISTORY_CONTROL,
        m.HISTORY_CANDLES,
        m.HISTORY_CONTINUOUS,
        m.HISTORY_DAILY,
        m.HISTORY_READ,
        m.HISTORY_READ_PART,
        m.HISTORY_DELETE,
        m.CALENDAR_UPDATED,
        m.STREAMS_UPDATED,
        m.SETTINGS_UPDATED,
        m.INSTRUMENTS_UPDATED,
        m.ACCOUNTS_UPDATED,
        PROCESS,
        m.TELEMETRY_COLLECT,
    ),
    STRATEGY: (
        each(m.MD_MINUTE_EXCHANGE),
        m.CALENDAR_UPDATED,
        m.STRATEGY_RPC,
        each(m.STRATEGY_EVENT),
        PROCESS,
        m.TELEMETRY_COLLECT,
    ),
}

STREAMS: dict[str, tuple[str, ...]] = {
    BACKEND: (
        m.JOBS_STREAM,
        m.UPDATES_STREAM,
        m.ORDER_COMMANDS_STREAM,
        m.ORDER_EVENTS_STREAM,
        m.LEG_EVENTS_STREAM,
        m.STRATEGY_EVENTS_STREAM,
    ),
    ENGINE: (m.ORDER_COMMANDS_STREAM, m.ORDER_EVENTS_STREAM, m.UPDATES_STREAM),
    LEGS: (
        m.ORDER_COMMANDS_STREAM,
        m.ORDER_EVENTS_STREAM,
        m.LEG_EVENTS_STREAM,
        m.STRATEGY_EVENTS_STREAM,
        m.UPDATES_STREAM,
        LEG_STATE_STREAM,
    ),
    SCHEDULER: (m.JOBS_STREAM,),
    STREAM: (m.UPDATES_STREAM, m.JOBS_STREAM),
    HISTORY: (m.JOBS_STREAM,),
    STRATEGY: (),
}

CONSUMERS: dict[str, tuple[tuple[str, str], ...]] = {
    BACKEND: (
        (m.JOBS_STREAM, "backend-instruments"),
        (m.JOBS_STREAM, "backend-auto-login"),
        (m.JOBS_STREAM, "backend-stream-universes"),
        (m.JOBS_STREAM, "backend-calendar-sync"),
        (m.JOBS_STREAM, "backend-updates-cleanup"),
        (m.JOBS_STREAM, "backend-candles-persist"),
        (m.JOBS_STREAM, "backend-trades-build"),
        (m.UPDATES_STREAM, "backend-updates"),
        (m.ORDER_EVENTS_STREAM, "backend-orders"),
        (m.LEG_EVENTS_STREAM, "backend-legs"),
        (m.STRATEGY_EVENTS_STREAM, "backend-strategies"),
    ),
    ENGINE: ((m.ORDER_COMMANDS_STREAM, "engine"),),
    LEGS: ((m.ORDER_EVENTS_STREAM, "legs"),),
    SCHEDULER: (),
    STREAM: (),
    HISTORY: ((m.JOBS_STREAM, "history-sync"), (m.JOBS_STREAM, "history-backfill")),
    STRATEGY: (),
}

WATCHED: dict[str, tuple[str, ...]] = {LEGS: (LEG_STATE_STREAM,)}

API = "$JS.API"


def stream_api(stream: str) -> tuple[str, ...]:
    return (f"{API}.STREAM.CREATE.{stream}", f"{API}.STREAM.UPDATE.{stream}", f"{API}.STREAM.INFO.{stream}")


def consumer_api(stream: str, consumer: str) -> tuple[str, ...]:
    return (
        f"{API}.CONSUMER.INFO.{stream}.{consumer}",
        f"{API}.CONSUMER.CREATE.{stream}.{consumer}",
        f"{API}.CONSUMER.CREATE.{stream}.{consumer}.>",
        f"{API}.CONSUMER.DURABLE.CREATE.{stream}.{consumer}",
        f"{API}.CONSUMER.MSG.NEXT.{stream}.{consumer}",
        f"$JS.ACK.{stream}.{consumer}.>",
        f"$JS.ACK.*.*.{stream}.{consumer}.>",
    )


def watch_api(stream: str) -> tuple[str, ...]:
    return (
        f"{API}.STREAM.NAMES",
        f"{API}.CONSUMER.CREATE.{stream}",
        f"{API}.CONSUMER.CREATE.{stream}.>",
        f"{API}.CONSUMER.INFO.{stream}.*",
        f"{API}.CONSUMER.DELETE.{stream}.*",
        f"$JS.FC.{stream}.>",
    )


def inbox_prefix(service: str) -> str:
    return INBOX.format(service=service)


def unique(subjects) -> list[str]:
    return list(dict.fromkeys(subjects))


def publish_allow(service: str) -> list[str]:
    subjects = list(PUBLISH[service])
    for stream in STREAMS[service]:
        subjects += stream_api(stream)
    for stream, consumer in CONSUMERS[service]:
        subjects += consumer_api(stream, consumer)
    for stream in WATCHED.get(service, ()):
        subjects += watch_api(stream)
    return unique(subjects)


def subscribe_allow(service: str) -> list[str]:
    subjects = [subject.format(service=service) for subject in SUBSCRIBE[service]]
    return unique([*subjects, f"{inbox_prefix(service)}.>"])


def matches(pattern: str, subject: str) -> bool:
    wanted, given = pattern.split("."), subject.split(".")
    for index, token in enumerate(wanted):
        if token == ">":
            return len(given) > index
        if index >= len(given):
            return False
        if token != "*" and token != given[index]:
            return False
        if token == "*" and given[index] == ">":
            return False
    return len(wanted) == len(given)


def allowed(patterns, subject: str) -> bool:
    return any(matches(pattern, subject) for pattern in patterns)


def may_publish(service: str, subject: str) -> bool:
    return allowed(publish_allow(service), subject)


def may_subscribe(service: str, subject: str) -> bool:
    return allowed(subscribe_allow(service), subject)
