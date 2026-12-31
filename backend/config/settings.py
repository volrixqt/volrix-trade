import os
from dataclasses import dataclass
from pathlib import Path

from core.security import keystore


def _flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


INSTRUMENT_URLS = {
    "angelone": "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json",
    "kite": "https://api.kite.trade/instruments",
    "fyers": "https://public.fyers.in/sym_details/{segment}.csv",
    "fivepaisa": "https://openapi.5paisa.com/VendorsAPI/Service1.svc/ScripMaster/segment/All",
    "pocketful": "https://algo.pocketful.in/api/v1/contract/Compact?info=download&exchanges=NSE,NFO,BSE,BFO,MCX",
    "upstox": "https://assets.upstox.com/market-quote/instruments/exchange/complete.json.gz",
    "arrow": "https://edge.arrow.trade/all",
    "nubra": "https://api.nubra.io/refdata/refdata/{date}?exchange={exchange}",
    "kotak": "https://mis.kotaksecurities.com/script-details/1.0/masterscrip/file-paths",
    "delta": (
        "https://api.india.delta.exchange/v2/products"
        "?contract_types=perpetual_futures,futures,call_options,put_options&states=live&page_size=1000"
    ),
}

CALENDAR_URL = "https://api.volrix.ai/calendar/events"

VOLRIX_API_URL = "https://api.volrix.ai"
VOLRIX_WEB_URL = "https://app.volrix.ai"
PUBLIC_IP_URLS = (
    "https://api.ipify.org",
    "https://checkip.amazonaws.com",
    "https://ipv4.icanhazip.com",
    "https://api64.ipify.org",
)

UNIVERSE_URLS = {
    "niftyindices": "https://niftyindices.com/IndexConstituent",
    "nse": "https://www.nseindia.in",
}


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    cookie_secure: bool
    session_ttl_hours: int
    public_url: str
    encryption_key: str | None
    instrument_urls: dict[str, str]
    universe_urls: dict[str, str]
    instrument_retention_days: int
    updates_retention_days: int
    telegram_api_url: str
    auto_login_retry_seconds: float
    calendar_url: str
    public_ip_urls: tuple[str, ...]
    delta_products_every: float = 300.0
    volrix_api_url: str = VOLRIX_API_URL
    caddy_url: str = "http://caddy"
    volrix_web_url: str = VOLRIX_WEB_URL
    trusted_proxy_hops: int = 1
    api_docs: bool = False
    allowed_origins: tuple[str, ...] = ()
    max_body_bytes: int = 1024 * 1024
    volrix_api_internal_url: str | None = None

    @property
    def database_path(self) -> Path:
        return self.data_dir / "volrix.db"

    def database_url(self, *, sync: bool = False) -> str:
        driver = "sqlite" if sync else "sqlite+aiosqlite"
        return f"{driver}:///{self.database_path}"


def load_settings() -> Settings:
    return Settings(
        data_dir=Path(os.environ.get("DATA_DIR", "data")).resolve(),
        cookie_secure=_flag("COOKIE_SECURE", False),
        session_ttl_hours=int(os.environ.get("SESSION_TTL_HOURS", "168")),
        public_url=os.environ.get("PUBLIC_URL", "http://localhost:8080").rstrip("/"),
        encryption_key=keystore.read(keystore.ENCRYPTION_ENV),
        instrument_urls={
            broker: os.environ.get(f"INSTRUMENTS_URL_{broker.upper()}") or url
            for broker, url in INSTRUMENT_URLS.items()
        },
        universe_urls={
            name: (os.environ.get(f"UNIVERSES_URL_{name.upper()}") or url).rstrip("/")
            for name, url in UNIVERSE_URLS.items()
        },
        instrument_retention_days=int(os.environ.get("INSTRUMENTS_RETENTION_DAYS", "30")),
        updates_retention_days=int(os.environ.get("UPDATES_RETENTION_DAYS", "30")),
        telegram_api_url=(os.environ.get("TELEGRAM_API_URL") or "https://api.telegram.org").rstrip("/"),
        auto_login_retry_seconds=float(os.environ.get("AUTO_LOGIN_RETRY_SECONDS", "120")),
        calendar_url=(os.environ.get("CALENDAR_URL") or CALENDAR_URL).rstrip("/"),
        delta_products_every=float(os.environ.get("DELTA_PRODUCTS_EVERY_SECONDS", "300")),
        volrix_api_url=(os.environ.get("VOLRIX_API_URL") or VOLRIX_API_URL).rstrip("/"),
        volrix_web_url=(os.environ.get("VOLRIX_WEB_URL") or VOLRIX_WEB_URL).rstrip("/"),
        volrix_api_internal_url=(os.environ.get("VOLRIX_API_INTERNAL_URL") or "").strip().rstrip("/") or None,
        public_ip_urls=tuple(
            url.strip()
            for url in (os.environ.get("PUBLIC_IP_URLS") or ",".join(PUBLIC_IP_URLS)).split(",")
            if url.strip()
        ),
        trusted_proxy_hops=max(0, int(os.environ.get("TRUSTED_PROXY_HOPS", "1"))),
        api_docs=_flag("API_DOCS", False),
        allowed_origins=tuple(
            origin.strip().rstrip("/").lower()
            for origin in os.environ.get("ALLOWED_ORIGINS", "").split(",")
            if origin.strip()
        ),
        max_body_bytes=max(1024, int(os.environ.get("MAX_BODY_BYTES", str(1024 * 1024)))),
    )


settings = load_settings()
