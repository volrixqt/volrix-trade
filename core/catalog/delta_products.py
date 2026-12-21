from __future__ import annotations

import json
import os
import shutil
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .instruments import BrokerSymbol, Instrument

IST = ZoneInfo("Asia/Kolkata")
BROKER = "delta"
SEGMENT = "DELTA_FO"
EXCHANGE = "DELTA"
KEY_PREFIX = f"{SEGMENT}:"
PRODUCTS_DIR = "delta"
PRODUCTS_FILE = "products.json"
PREVIOUS_FILE = "products.previous.json"
CONTRACT_TYPES = {
    "perpetual_futures": "FUT",
    "futures": "FUT",
    "call_options": "CE",
    "put_options": "PE",
}
WRITING = threading.Lock()
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


def is_delta_key(key: str | None) -> bool:
    return bool(key) and key.upper().startswith(KEY_PREFIX)


def product_id_of(key: str) -> int | None:
    raw = key[len(KEY_PREFIX) :] if is_delta_key(key) else ""
    return int(raw) if raw.isdigit() else None


def products_root(data_dir: Path | str) -> Path:
    return Path(data_dir) / PRODUCTS_DIR


def products_path(data_dir: Path | str) -> Path:
    return products_root(data_dir) / PRODUCTS_FILE


def _text(value: Any) -> str | None:
    out = str(value).strip() if value is not None else ""
    return out or None


def _decimal(value: Any) -> Decimal | None:
    raw = _text(value)
    if raw is None:
        return None
    try:
        number = Decimal(raw)
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    number = number.normalize()
    return number.quantize(Decimal(1)) if number.as_tuple().exponent > 0 else number


def _moment(value: Any) -> datetime | None:
    raw = _text(value)
    if raw is None:
        return None
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _asset(value: Any) -> str | None:
    return _text(value.get("symbol")) if isinstance(value, dict) else _text(value)


def _plain(number: Decimal | None) -> str | None:
    return None if number is None else format(number, "f")


@dataclass(frozen=True, slots=True)
class DeltaProduct:
    product_id: int
    symbol: str
    description: str | None
    contract_type: str
    underlying: str
    quoting_asset: str | None
    settling_asset: str | None
    contract_value: Decimal | None
    contract_unit: str | None
    notional_type: str | None
    tick_size: Decimal
    strike: Decimal | None
    settlement_time: datetime | None
    state: str
    trading_status: str | None
    position_size_limit: int | None
    launch_time: datetime | None = None

    @property
    def key(self) -> str:
        return f"{KEY_PREFIX}{self.product_id}"

    @property
    def instrument_type(self) -> str:
        return CONTRACT_TYPES[self.contract_type]

    @property
    def perpetual(self) -> bool:
        return self.contract_type == "perpetual_futures"

    @property
    def expiry(self) -> date | None:
        if self.perpetual or self.settlement_time is None:
            return None
        return self.settlement_time.astimezone(IST).date()

    @property
    def display_name(self) -> str:
        if self.perpetual:
            return f"{self.symbol} PERP"
        expiry = self.expiry
        when = f"{expiry.day:02d} {MONTHS[expiry.month - 1]} {expiry.year}" if expiry else "?"
        if self.instrument_type == "FUT":
            return f"{self.underlying} {when} FUT"
        return f"{self.underlying} {when} {_plain(self.strike)} {self.instrument_type}"

    def instrument(self) -> Instrument:
        return Instrument(
            key=self.key,
            segment=SEGMENT,
            exchange=EXCHANGE,
            token=self.product_id,
            symbol=self.symbol,
            name=self.underlying,
            display_name=self.display_name,
            instrument_type=self.instrument_type,
            series=self.contract_type,
            expiry=self.expiry,
            strike=self.strike,
            tick_size=self.tick_size,
            lot_size=1,
            freeze_qty=None,
            max_order_qty=None,
            tradable=True,
            brokers={BROKER: BrokerSymbol(self.symbol, str(self.product_id), EXCHANGE, 1, None, 1)},
        )

    def contract(self) -> dict[str, str | None]:
        return {
            "contract_type": self.contract_type,
            "underlying": self.underlying,
            "contract_value": _plain(self.contract_value),
            "contract_unit": self.contract_unit,
            "quoting_asset": self.quoting_asset,
            "settling_asset": self.settling_asset,
            "notional_type": self.notional_type,
            "trading_status": self.trading_status,
            "settlement_time": self.settlement_time.isoformat() if self.settlement_time else None,
        }

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        for name in ("contract_value", "tick_size", "strike"):
            data[name] = _plain(data[name])
        data["settlement_time"] = self.settlement_time.isoformat() if self.settlement_time else None
        data["launch_time"] = self.launch_time.isoformat() if self.launch_time else None
        return data

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> DeltaProduct:
        return cls(
            product_id=int(data["product_id"]),
            symbol=data["symbol"],
            description=data.get("description"),
            contract_type=data["contract_type"],
            underlying=data["underlying"],
            quoting_asset=data.get("quoting_asset"),
            settling_asset=data.get("settling_asset"),
            contract_value=_decimal(data.get("contract_value")),
            contract_unit=data.get("contract_unit"),
            notional_type=data.get("notional_type"),
            tick_size=Decimal(data["tick_size"]),
            strike=_decimal(data.get("strike")),
            settlement_time=_moment(data.get("settlement_time")),
            state=data["state"],
            trading_status=data.get("trading_status"),
            position_size_limit=data.get("position_size_limit"),
            launch_time=_moment(data.get("launch_time")),
        )


def parse(item: dict[str, Any]) -> DeltaProduct | None:
    raw_id = _text(item.get("id"))
    symbol = _text(item.get("symbol"))
    contract_type = _text(item.get("contract_type"))
    underlying = (_asset(item.get("underlying_asset")) or "").upper()
    tick = _decimal(item.get("tick_size"))
    state = (_text(item.get("state")) or "").lower()
    if not raw_id or not raw_id.isdigit() or not symbol or contract_type not in CONTRACT_TYPES:
        return None
    if not underlying or tick is None or tick <= 0 or state != "live":
        return None
    strike = _decimal(item.get("strike_price"))
    settlement = _moment(item.get("settlement_time"))
    if CONTRACT_TYPES[contract_type] in ("CE", "PE") and (strike is None or strike <= 0):
        return None
    if contract_type != "perpetual_futures" and settlement is None:
        return None
    limit = _text(item.get("position_size_limit"))
    return DeltaProduct(
        product_id=int(raw_id),
        symbol=symbol,
        description=_text(item.get("description")),
        contract_type=contract_type,
        underlying=underlying,
        quoting_asset=_asset(item.get("quoting_asset")),
        settling_asset=_asset(item.get("settling_asset")),
        contract_value=_decimal(item.get("contract_value")),
        contract_unit=_text(item.get("contract_unit_currency")),
        notional_type=_text(item.get("notional_type")),
        tick_size=tick,
        strike=strike if CONTRACT_TYPES[contract_type] in ("CE", "PE") else None,
        settlement_time=None if contract_type == "perpetual_futures" else settlement,
        state=state,
        trading_status=_text(item.get("trading_status")),
        position_size_limit=int(limit) if limit and limit.isdigit() else None,
        launch_time=_moment(item.get("launch_time")),
    )


@dataclass(frozen=True)
class DeltaProducts:
    fetched_at: datetime
    day: date
    products: dict[int, DeltaProduct]

    def __len__(self) -> int:
        return len(self.products)

    def get(self, key: str) -> DeltaProduct | None:
        product_id = product_id_of(key)
        return self.products.get(product_id) if product_id is not None else None

    def instrument(self, key: str) -> Instrument | None:
        product = self.get(key)
        return product.instrument() if product else None

    def search(self, q: str, limit: int) -> tuple[list[DeltaProduct], bool]:
        words = q.upper().split()[:6]
        if not words:
            return [], False
        exact = " ".join(words)
        found = [
            p
            for p in self.products.values()
            if all(
                w in p.symbol.upper() or w in p.display_name.upper() or w == p.underlying or w == p.key
                for w in words
            )
        ]
        found.sort(
            key=lambda p: (
                0 if exact in (p.symbol.upper(), p.underlying, p.key) else 1,
                {"FUT": 0, "CE": 1, "PE": 1}[p.instrument_type],
                0 if p.perpetual else 1,
                p.expiry or date.min,
                p.underlying,
                p.strike or Decimal(0),
                p.symbol,
            )
        )
        return found[:limit], len(found) > limit


def write(path: Path, products: list[DeltaProduct], fetched_at: datetime, day: date | None = None) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "fetched_at": fetched_at.astimezone(UTC).isoformat(),
        "day": (day or fetched_at.astimezone(IST).date()).isoformat(),
        "products": [p.to_json() for p in sorted(products, key=lambda p: p.product_id)],
    }
    tmp = temporary(path)
    try:
        tmp.write_text(json.dumps(body, separators=(",", ":")))
        with WRITING:
            if path.is_file():
                previous = temporary(path.with_name(PREVIOUS_FILE))
                shutil.copyfile(path, previous)
                previous.replace(path.with_name(PREVIOUS_FILE))
            tmp.replace(path)
            return path.stat().st_size
    finally:
        tmp.unlink(missing_ok=True)


def temporary(path: Path) -> Path:
    return path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def read(path: Path) -> DeltaProducts | None:
    try:
        body = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    fetched = _moment(body.get("fetched_at")) or datetime.fromtimestamp(path.stat().st_mtime, UTC)
    products = {}
    for row in body.get("products") or []:
        product = DeltaProduct.from_json(row)
        products[product.product_id] = product
    try:
        day = date.fromisoformat(body["day"])
    except (KeyError, TypeError, ValueError):
        day = fetched.astimezone(IST).date()
    return DeltaProducts(fetched_at=fetched, day=day, products=products)


def load(data_dir: Path | str) -> DeltaProducts | None:
    return read(products_path(data_dir))


class ProductsCache:
    def __init__(self, data_dir: Path | str):
        self.path = products_path(data_dir)
        self._lock = threading.Lock()
        self._stamp: int | None = None
        self._products: DeltaProducts | None = None

    def current(self) -> DeltaProducts | None:
        try:
            stamp = self.path.stat().st_mtime_ns
        except OSError:
            return None
        with self._lock:
            if stamp != self._stamp:
                self._products = read(self.path)
                self._stamp = stamp
            return self._products

    def stale(self) -> bool:
        try:
            return self.path.stat().st_mtime_ns != self._stamp
        except OSError:
            return self._stamp is not None
