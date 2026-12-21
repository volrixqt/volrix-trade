from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.catalog.instruments import Instrument
    from core.trading.orders import OrderRequest


@dataclass(frozen=True)
class Window:
    limit: int
    seconds: float


SECOND, MINUTE, HOUR, DAY = 1.0, 60.0, 3600.0, 86400.0

ORDERS = "orders"
ORDER_BOOK = "order_book"
TRADE_BOOK = "trade_book"
QUOTES = "quotes"
OTHER = "other"
CATEGORIES = (ORDERS, ORDER_BOOK, TRADE_BOOK, QUOTES, OTHER)


@dataclass(frozen=True)
class RateLimits:
    orders: tuple[Window, ...]
    order_book: tuple[Window, ...]
    trade_book: tuple[Window, ...]
    quotes: tuple[Window, ...]
    other: tuple[Window, ...]
    broker_wide: tuple[Window, ...] = ()
    sources: tuple[str, ...] = ()

    def windows(self, category: str) -> tuple[Window, ...]:
        if category not in CATEGORIES:
            raise ValueError(f"unknown call category {category!r}")
        return getattr(self, category)


RATE_LIMITS: dict[str, RateLimits] = {
    "kite": RateLimits(
        orders=(Window(10, SECOND), Window(400, MINUTE), Window(5000, DAY)),
        order_book=(Window(10, SECOND),),
        trade_book=(Window(10, SECOND),),
        quotes=(Window(1, SECOND),),
        other=(Window(10, SECOND),),
        broker_wide=(Window(10, SECOND),),
        sources=(
            "https://kite.trade/docs/connect/v3/exceptions/#api-rate-limit",
            "https://kite.trade/forum/discussion/comment/51556/",
        ),
    ),
    "fyers": RateLimits(
        orders=(Window(10, SECOND), Window(200, MINUTE)),
        order_book=(Window(10, SECOND), Window(200, MINUTE)),
        trade_book=(Window(10, SECOND), Window(200, MINUTE)),
        quotes=(Window(5, SECOND), Window(50, MINUTE), Window(5000, DAY)),
        other=(Window(10, SECOND), Window(200, MINUTE)),
        broker_wide=(Window(10, SECOND), Window(200, MINUTE), Window(100_000, DAY)),
        sources=(
            "https://fyers.in/api-docs/v3/getting-started/plans-and-limits/",
            "https://fyers.in/api-docs/v3/getting-started/guides/order-placement-guide/",
        ),
    ),
    "fivepaisa": RateLimits(
        orders=(Window(10, SECOND),),
        order_book=(Window(5, SECOND),),
        trade_book=(Window(5, SECOND),),
        quotes=(Window(5, SECOND),),
        other=(Window(5, SECOND),),
        sources=(
            "https://tradebetter.5paisa.com/t/important-update-sebi-algo-compliance-effective-1st-april/761",
            "https://tradebetter.5paisa.com/t/what-is-the-rate-limit-for-xstream-api/73",
        ),
    ),
    "angelone": RateLimits(
        orders=(Window(9, SECOND), Window(500, MINUTE), Window(1000, HOUR)),
        order_book=(Window(1, SECOND),),
        trade_book=(Window(1, SECOND),),
        quotes=(Window(10, SECOND), Window(500, MINUTE), Window(5000, HOUR)),
        other=(Window(1, SECOND),),
        sources=("https://smartapi.angelbroking.com/docs/RateLimit",),
    ),
    "pocketful": RateLimits(
        orders=(Window(10, SECOND), Window(250, MINUTE), Window(1000, HOUR), Window(7000, DAY)),
        order_book=(Window(5, SECOND), Window(125, MINUTE), Window(500, HOUR), Window(3500, DAY)),
        trade_book=(Window(10, SECOND), Window(250, MINUTE), Window(1000, HOUR), Window(7000, DAY)),
        quotes=(Window(10, SECOND), Window(1000, MINUTE), Window(5000, HOUR), Window(10000, DAY)),
        other=(Window(20, SECOND),),
        sources=("https://api.pocketful.in/docs/curl/annexure",),
    ),
    "upstox": RateLimits(
        orders=(Window(10, SECOND), Window(500, MINUTE), Window(2000, 30 * MINUTE)),
        order_book=(Window(50, SECOND), Window(500, MINUTE), Window(2000, 30 * MINUTE)),
        trade_book=(Window(50, SECOND), Window(500, MINUTE), Window(2000, 30 * MINUTE)),
        quotes=(Window(50, SECOND), Window(500, MINUTE), Window(2000, 30 * MINUTE)),
        other=(Window(50, SECOND), Window(500, MINUTE), Window(2000, 30 * MINUTE)),
        sources=("https://upstox.com/developer/api-documentation/rate-limiting",),
    ),
    "arrow": RateLimits(
        orders=(Window(10, SECOND),),
        order_book=(Window(5, SECOND),),
        trade_book=(Window(5, SECOND),),
        quotes=(Window(10, SECOND),),
        other=(Window(5, SECOND),),
        sources=("https://docs.arrow.trade/rest-api/rate-limits/",),
    ),
    "nubra": RateLimits(
        orders=(Window(10, SECOND),),
        order_book=(Window(5, SECOND),),
        trade_book=(Window(5, SECOND),),
        quotes=(Window(5, SECOND),),
        other=(Window(5, SECOND),),
        sources=(
            "https://nubra.io/products/api/docs/faq/rate_limits/index.html",
            "https://nubra.io/products/api/docs/rest-api-v3/RateLimits.html",
        ),
    ),
    "kotak": RateLimits(
        orders=(Window(10, SECOND),),
        order_book=(Window(5, SECOND),),
        trade_book=(Window(5, SECOND),),
        quotes=(Window(5, SECOND),),
        other=(Window(5, SECOND),),
        broker_wide=(Window(10, SECOND),),
        sources=(
            "https://github.com/Kotak-Neo/Kotak-Neo/blob/main/docs/troubleshooting.md",
            "https://github.com/Kotak-Neo/Kotak-Neo/blob/main/docs/static-ip-whitelisting.md",
        ),
    ),
    "delta": RateLimits(
        orders=(Window(10, SECOND), Window(1000, 5 * MINUTE)),
        order_book=(Window(2, SECOND), Window(450, 5 * MINUTE)),
        trade_book=(Window(1, SECOND), Window(200, 5 * MINUTE)),
        quotes=(Window(5, SECOND), Window(500, 5 * MINUTE)),
        other=(Window(2, SECOND), Window(300, 5 * MINUTE)),
        sources=("https://docs.delta.exchange/#rate-limits",),
    ),
    "paper": RateLimits(
        orders=(Window(20, SECOND),),
        order_book=(Window(10, SECOND),),
        trade_book=(Window(10, SECOND),),
        quotes=(Window(10, SECOND),),
        other=(Window(10, SECOND),),
        sources=("docs/execution.md#8-paper-broker",),
    ),
}


@dataclass(frozen=True)
class Capabilities:
    broker: str
    name: str
    order_types: frozenset[str]
    products: frozenset[str]
    tag_max: int
    rate_limits: RateLimits
    order_book_has_fills: bool = True
    segments: tuple[str, ...] = ("NSE_EQ", "NSE_FO", "BSE_FO", "MCX_FO")
    no_product: dict[str, str] = field(default_factory=dict)
    no_order_type: dict[str, str] = field(default_factory=dict)
    no_after_market: str | None = None
    no_ioc_segments: dict[str, str] = field(default_factory=dict)
    no_ioc: str | None = None
    extra: Callable[[OrderRequest, Instrument], tuple[str, str | None] | None] | None = None

    def unsupported(self, request: OrderRequest, instrument: Instrument) -> tuple[str, str | None] | None:
        if request.order_type in self.no_order_type:
            return self.no_order_type[request.order_type], "order_type"
        if request.product in self.no_product:
            return self.no_product[request.product], "product"
        if request.after_market and self.no_after_market:
            return self.no_after_market, "after_market"
        if request.validity == "IOC":
            if self.no_ioc:
                return self.no_ioc, "validity"
            if instrument.segment in self.no_ioc_segments:
                return self.no_ioc_segments[instrument.segment], "validity"
        if self.extra:
            return self.extra(request, instrument)
        return None


ALL_TYPES = frozenset({"MARKET", "LIMIT", "SL", "SL_M"})
ALL_PRODUCTS = frozenset({"INTRADAY", "DELIVERY", "CARRYFORWARD", "MTF"})


def _caps(broker: str, name: str, **kwargs) -> Capabilities:
    return Capabilities(
        broker=broker,
        name=name,
        order_types=ALL_TYPES,
        products=ALL_PRODUCTS,
        rate_limits=RATE_LIMITS[broker],
        **kwargs,
    )


def _nubra_after_market(request: OrderRequest, instrument: Instrument) -> tuple[str, str | None] | None:
    if not request.after_market:
        return None
    if request.order_type == "MARKET":
        return (
            "Nubra takes market orders only as IOC, which can't wait for the market to open. "
            "Use a LIMIT order after hours.",
            "order_type",
        )
    if request.validity == "IOC":
        return "An IOC order can't wait for the market to open. Use DAY after hours.", "validity"
    return None


DELTA_UNDERLYINGS = ("BTC", "ETH")
DELTA_CONTRACTS = ("perpetual_futures", "call_options", "put_options")


def _delta_scope(request: OrderRequest, instrument: Instrument) -> tuple[str, str | None] | None:
    if instrument.name in DELTA_UNDERLYINGS and instrument.series in DELTA_CONTRACTS:
        return None
    return (
        f"Volrix trades only BTC and ETH perpetuals and options on Delta Exchange, not {instrument.display_name}.",
        "instrument",
    )


DELTA_NO_PRODUCT = {
    "INTRADAY": "Delta has no intraday product: positions stay open until you close them. Use CARRYFORWARD.",
    "DELIVERY": "Delta trades derivatives only. Use CARRYFORWARD.",
    "MTF": "Delta has no MTF product.",
}
DELTA_NO_AFTER_MARKET = "Delta trades around the clock, so there are no after-market orders."


def _paper_rules(request: OrderRequest, instrument: Instrument) -> tuple[str, str | None] | None:
    if instrument.segment != "DELTA_FO":
        return None
    if request.product in DELTA_NO_PRODUCT:
        return DELTA_NO_PRODUCT[request.product], "product"
    if request.after_market:
        return DELTA_NO_AFTER_MARKET, "after_market"
    return _delta_scope(request, instrument)


CAPABILITIES: dict[str, Capabilities] = {
    "kite": _caps("kite", "Zerodha Kite", tag_max=20),
    "fyers": _caps(
        "fyers",
        "FYERS",
        tag_max=30,
        no_after_market="FYERS doesn't accept after-market orders through its API.",
    ),
    "fivepaisa": _caps(
        "fivepaisa",
        "5paisa",
        tag_max=20,
        no_product={"MTF": "MTF orders through 5paisa's API aren't verified yet."},
        no_ioc="IOC orders through 5paisa's API aren't verified yet; use DAY.",
    ),
    "angelone": _caps(
        "angelone",
        "Angel One",
        tag_max=19,
        no_product={"MTF": "Angel One's MTF product code isn't verified yet."},
        no_ioc_segments={"MCX_FO": "Angel One doesn't take IOC orders on MCX."},
    ),
    "pocketful": _caps(
        "pocketful",
        "Pocketful",
        tag_max=10,
        no_product={"MTF": "Pocketful's MTF product through the API isn't verified yet."},
    ),
    "upstox": _caps(
        "upstox",
        "Upstox",
        tag_max=40,
        no_product={"MTF": "MTF orders through Upstox's API aren't verified yet."},
    ),
    "arrow": _caps(
        "arrow",
        "Arrow",
        tag_max=16,
        no_product={"MTF": "Arrow's API has no MTF product."},
        no_after_market="Arrow's API has no after-market order option.",
    ),
    "nubra": _caps(
        "nubra",
        "Nubra",
        tag_max=16,
        no_product={"MTF": "Nubra's order API has no MTF product."},
        extra=_nubra_after_market,
    ),
    "kotak": _caps(
        "kotak",
        "Kotak Neo",
        tag_max=16,
        no_product={"MTF": "MTF orders through Kotak Neo's API aren't verified yet."},
        no_ioc_segments={"MCX_FO": "Kotak Neo takes only DAY orders on MCX."},
    ),
    "delta": _caps(
        "delta",
        "Delta Exchange",
        tag_max=32,
        segments=("DELTA_FO",),
        no_product=DELTA_NO_PRODUCT,
        no_after_market=DELTA_NO_AFTER_MARKET,
        extra=_delta_scope,
    ),
    "paper": _caps(
        "paper",
        "Paper broker",
        tag_max=20,
        segments=("NSE_EQ", "NSE_FO", "BSE_FO", "MCX_FO", "DELTA_FO"),
        extra=_paper_rules,
    ),
}


OI_YES = "yes"
OI_NO = "no"
OI_UNVERIFIED = "unverified"
FO_SEGMENTS = ("NSE_FO", "BSE_FO", "MCX_FO")


@dataclass(frozen=True)
class StreamLimits:
    connections: int
    per_connection: int
    unit: str
    oi: dict[str, str]
    verified: bool
    sources: tuple[str, ...]
    slots_per_instrument: dict[str, int] = field(default_factory=dict)
    note: str = ""
    public: bool = False
    recommended: bool = True
    caution: str = ""

    @property
    def total(self) -> int:
        return self.connections * self.per_connection

    def slots(self, segment: str, open_interest: bool = True) -> int:
        if not open_interest:
            return 1
        return self.slots_per_instrument.get(segment, 1)

    def oi_for(self, segment: str) -> str | None:
        if segment not in FO_SEGMENTS and segment not in self.oi:
            return None
        return self.oi.get(segment, OI_NO)


STREAMS: dict[str, StreamLimits] = {
    "kite": StreamLimits(
        connections=3,
        per_connection=3000,
        unit="instruments",
        oi={"NSE_FO": OI_YES, "BSE_FO": OI_YES, "MCX_FO": OI_YES},
        verified=True,
        sources=("https://kite.trade/docs/connect/v3/websocket/",),
        note="Full mode carries open interest for F&O and MCX contracts.",
    ),
    "angelone": StreamLimits(
        connections=3,
        per_connection=1000,
        unit="token and mode pairs",
        oi={"NSE_FO": OI_YES, "BSE_FO": OI_YES, "MCX_FO": OI_YES},
        verified=True,
        sources=("https://smartapi.angelbroking.com/docs/WebSocket2",),
        note="Carries open interest for F&O and MCX contracts. Needs the feed token from login.",
    ),
    "fyers": StreamLimits(
        connections=1,
        per_connection=5000,
        unit="symbols",
        oi={"NSE_FO": OI_NO, "BSE_FO": OI_NO, "MCX_FO": OI_NO},
        verified=True,
        sources=("https://fyers.in/api-docs/v3/getting-started/plans-and-limits/",),
        note=(
            "Assumes the Prime plan (5,000 symbols); a Standard plan is capped at 100 symbols. "
            "One WebSocket connection per user. Live open interest is not used; stream OI from another broker."
        ),
    ),
    "fivepaisa": StreamLimits(
        connections=1,
        per_connection=1000,
        unit="subscriptions",
        oi={"NSE_FO": OI_UNVERIFIED, "BSE_FO": OI_UNVERIFIED, "MCX_FO": OI_UNVERIFIED},
        verified=False,
        sources=("https://xstream.5paisa.com/dev-docs/market-data-system/web-socket",),
        slots_per_instrument={"NSE_FO": 2, "BSE_FO": 2, "MCX_FO": 2},
        note=(
            "5paisa does not publish WebSocket limits; 1,000 is provisional. Open interest takes a second "
            "subscription per contract while Stream open interest is on."
        ),
        recommended=False,
        caution=(
            "5paisa doesn't publish its stream limits (1,000 is a placeholder), open interest takes a second "
            "subscription per contract, and the feed hasn't been checked live. Use it as a backup only."
        ),
    ),
    "delta": StreamLimits(
        connections=2,
        per_connection=1500,
        unit="instruments",
        oi={"DELTA_FO": OI_YES},
        verified=True,
        sources=("https://docs.delta.exchange/#websocket-feed",),
        note=(
            "Public feed, no login required. Supports BTC and ETH options, futures and spot indices. "
            "Open interest updates every 5 s."
        ),
        public=True,
    ),
    "upstox": StreamLimits(
        connections=2,
        per_connection=1000,
        unit="instruments",
        oi={"NSE_FO": OI_YES, "BSE_FO": OI_YES, "MCX_FO": OI_YES},
        verified=True,
        sources=(
            "https://upstox.com/developer/api-documentation/v3/get-market-data-feed",
            "https://assets.upstox.com/feed/market-data-feed/v3/MarketDataFeed.proto",
        ),
        note=(
            "Up to 2 connections per user, 1,000 instruments per connection. "
            "Updates are sampled roughly once per second."
        ),
    ),
    "kotak": StreamLimits(
        connections=2,
        per_connection=3000,
        unit="tokens",
        oi={"NSE_FO": OI_YES, "BSE_FO": OI_YES, "MCX_FO": OI_YES},
        verified=True,
        sources=(
            "https://github.com/Kotak-Neo/Kotak-Neo/blob/main/docs/market-data-apis/websocket.md",
            "https://www.kotakneo.com/bulletins/trade-api-market-feed-migration-15-september-2026/",
        ),
        note="Up to 2 connections per user, 3,000 tokens per connection. Carries open interest.",
        recommended=False,
        caution=(
            "Kotak's SFeed is about three months old: its SDK has needed several reconnect fixes, updates appear "
            "to be conflated to about one a second, volume and OI units aren't documented, and a refused login "
            "can look like silence. Use it as a backup until it has been checked live."
        ),
    ),
    "arrow": StreamLimits(
        connections=2,
        per_connection=1000,
        unit="instruments",
        oi={"NSE_FO": OI_YES, "BSE_FO": OI_YES, "MCX_FO": OI_YES},
        verified=True,
        sources=("https://docs.arrow.trade/rest-api/market-data/",),
        note="Up to 2 connections per account, 1,000 instruments per connection. Carries open interest.",
        recommended=False,
        caution=(
            "Arrow's stream limits are measured, not published, times are whole seconds, MCX units aren't documented, and the packet "
            "format has changed twice in 2026. Use it as a backup until it has been checked live."
        ),
    ),
    "pocketful": StreamLimits(
        connections=2,
        per_connection=1000,
        unit="instruments",
        oi={"NSE_FO": OI_YES, "BSE_FO": OI_YES, "MCX_FO": OI_YES},
        verified=True,
        sources=(
            "https://api.pocketful.in/docs/curl/detailed-marketdata",
            "https://github.com/pocketful-tech/Pocketfulapi-python",
        ),
        note="Up to 2 connections per account, 1,000 instruments per connection. Carries open interest.",
        recommended=False,
        caution=(
            "Pocketful's feed is documented only by sample packets: no limits, no error behaviour, and nobody has "
            "published a check against a live account. Use it as a backup until it has been checked live."
        ),
    ),
    "nubra": StreamLimits(
        connections=2,
        per_connection=2000,
        unit="instruments",
        oi={"NSE_FO": OI_YES, "BSE_FO": OI_YES, "MCX_FO": OI_UNVERIFIED},
        verified=True,
        sources=(
            "https://nubra.io/products/api/docs/rest-api-v3/market-data/realtime-data.html",
            "https://nubra.io/products/api/docs/python-sdk-v3/realtime-data/subscription-limits.html",
        ),
        note=(
            "Up to 2 connections per account, 2,000 instruments per connection. "
            "Open interest updates roughly once per second."
        ),
        recommended=False,
        caution=(
            "Nubra's feed has no average price or trade time, open interest arrives separately about once a second, "
            "and nothing is streamed before the open or after the close. Use it as a backup until it has been "
            "checked in market hours."
        ),
    ),
}

QUOTE_BATCH: dict[str, int] = {
    "kite": 1000,
    "fyers": 50,
    "angelone": 50,
    "fivepaisa": 50,
    "upstox": 500,
    "kotak": 50,
    "arrow": 50,
    "pocketful": 1,
    "nubra": 1,
}

NO_STREAM: dict[str, str] = {
    "paper": "Paper accounts simulate orders against the stream's prices; they have no market feed of their own.",
}

INDEX_CODES: dict[str, dict[str, tuple[str, str, int | str]]] = {
    "fivepaisa": {
        "NSE_INDEX:26000": ("N", "C", 999920000),
        "NSE_INDEX:26009": ("N", "C", 999920005),
        "NSE_INDEX:26037": ("N", "C", 999920041),
        "NSE_INDEX:26074": ("N", "C", 999920043),
        "NSE_INDEX:26013": ("N", "C", 999920001),
        "NSE_INDEX:26017": ("N", "C", 999920019),
        "BSE_INDEX:19000": ("B", "C", 999901),
        "BSE_INDEX:19012": ("B", "C", 999903),
    },
    "pocketful": {
        "NSE_INDEX:26000": ("NSE", "", 26000),
        "NSE_INDEX:26009": ("NSE", "", 26009),
        "NSE_INDEX:26037": ("NSE", "", 26037),
        "NSE_INDEX:26074": ("NSE", "", 26074),
        "NSE_INDEX:26013": ("NSE", "", 26013),
        "NSE_INDEX:26017": ("NSE", "", 26017),
        "BSE_INDEX:19000": ("BSE", "", 1),
        "BSE_INDEX:19012": ("BSE", "", 12),
    },
    "kotak": {
        "NSE_INDEX:26000": ("nse_cm", "", "Nifty 50"),
        "NSE_INDEX:26009": ("nse_cm", "", "Nifty Bank"),
        "NSE_INDEX:26037": ("nse_cm", "", "Nifty Fin Service"),
        "NSE_INDEX:26074": ("nse_cm", "", "NIFTY MID SELECT"),
        "NSE_INDEX:26013": ("nse_cm", "", "Nifty Next 50"),
        "NSE_INDEX:26017": ("nse_cm", "", "INDIA VIX"),
        "BSE_INDEX:19000": ("bse_cm", "", "SENSEX"),
        "BSE_INDEX:19012": ("bse_cm", "", "BANKEX"),
    },
    "nubra": {
        "NSE_INDEX:26000": ("NSE", "", "NIFTY"),
        "NSE_INDEX:26009": ("NSE", "", "BANKNIFTY"),
        "NSE_INDEX:26037": ("NSE", "", "FINNIFTY"),
        "NSE_INDEX:26074": ("NSE", "", "MIDCPNIFTY"),
        "NSE_INDEX:26013": ("NSE", "", "NIFTYNXT50"),
        "NSE_INDEX:26017": ("NSE", "", "INDIA_VIX"),
        "BSE_INDEX:19000": ("BSE", "", "SENSEX"),
        "BSE_INDEX:19012": ("BSE", "", "BANKEX"),
    },
}


def quote_windows(broker: str) -> tuple[Window, ...]:
    limits = RATE_LIMITS[broker]
    return limits.quotes + limits.broker_wide
