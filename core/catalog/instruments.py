from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

SEGMENTS = {
    "NSE_EQ": "NSE",
    "NSE_FO": "NSE",
    "BSE_EQ": "BSE",
    "BSE_FO": "BSE",
    "MCX_FO": "MCX",
}
INDEX_SEGMENTS = {"NSE_INDEX": "NSE", "BSE_INDEX": "BSE", "MCX_INDEX": "MCX"}
ALL_SEGMENTS = {**SEGMENTS, **INDEX_SEGMENTS}

INSTRUMENT_TYPES = ("EQ", "FUT", "CE", "PE", "INDEX")

PRIMARY = "angelone"
BROKER_IDS = (
    "angelone",
    "kite",
    "fyers",
    "fivepaisa",
    "pocketful",
    "upstox",
    "arrow",
    "nubra",
    "kotak",
)
SIMULATED_BROKERS = ("paper",)

INSTRUMENTS_DIR = "instruments"
INSTRUMENTS_FILE = "instruments.parquet"
CURRENT_LINK = "current"

INSTRUMENT_COLUMNS = (
    "key",
    "segment",
    "exchange",
    "token",
    "symbol",
    "name",
    "display_name",
    "instrument_type",
    "series",
    "expiry",
    "strike",
    "tick_size",
    "lot_size",
    "freeze_qty",
    "max_order_qty",
    "tradable",
)

SYMBOL_COLUMNS = (
    "key",
    "symbol",
    "token",
    "exchange",
    "lot_size",
    "expiry",
    "freeze_qty",
    "qty_multiplier",
)


def symbols_file(broker: str) -> str:
    return f"symbols_{broker}.parquet"


def instruments_root(data_dir: Path | str) -> Path:
    return Path(data_dir) / INSTRUMENTS_DIR


def current_dir(data_dir: Path | str) -> Path | None:
    link = instruments_root(data_dir) / CURRENT_LINK
    try:
        target = link.resolve(strict=True)
    except (FileNotFoundError, RuntimeError):
        return None
    return target if (target / INSTRUMENTS_FILE).is_file() else None


@dataclass(slots=True, frozen=True)
class BrokerSymbol:
    symbol: str
    token: str
    exchange: str
    lot_size: int | None
    freeze_qty: int | None
    qty_multiplier: int | None


@dataclass(slots=True)
class Instrument:
    key: str
    segment: str
    exchange: str
    token: int
    symbol: str
    name: str
    display_name: str
    instrument_type: str
    series: str | None
    expiry: date | None
    strike: Decimal | None
    tick_size: Decimal | None
    lot_size: int
    freeze_qty: int | None
    max_order_qty: int | None
    tradable: bool
    brokers: dict[str, BrokerSymbol] = field(default_factory=dict)


def simulated_symbol(instrument: Instrument) -> BrokerSymbol:
    return BrokerSymbol(
        symbol=instrument.symbol,
        token=str(instrument.token),
        exchange=instrument.exchange,
        lot_size=instrument.lot_size,
        freeze_qty=instrument.freeze_qty,
        qty_multiplier=1,
    )


def broker_mapping(instrument: Instrument, broker: str) -> BrokerSymbol | None:
    if broker in SIMULATED_BROKERS:
        return simulated_symbol(instrument)
    return instrument.brokers.get(broker)


class UnknownInstrument(KeyError):
    pass


class QuantityUnitUnknown(ValueError):
    pass


@dataclass(slots=True)
class InstrumentMaster:
    day: date
    directory: Path
    instruments: dict[str, Instrument]
    brokers: tuple[str, ...]

    def __len__(self) -> int:
        return len(self.instruments)

    def get(self, key: str) -> Instrument | None:
        return self.instruments.get(key)

    def require(self, key: str) -> Instrument:
        try:
            return self.instruments[key]
        except KeyError:
            raise UnknownInstrument(key) from None

    def broker_symbol(self, key: str, broker: str) -> BrokerSymbol | None:
        instrument = self.instruments.get(key)
        return broker_mapping(instrument, broker) if instrument else None

    def broker_quantity(self, key: str, broker: str, quantity: int) -> int:
        mapped = self.broker_symbol(key, broker)
        if mapped is None:
            raise UnknownInstrument(f"{key} at {broker}")
        if mapped.qty_multiplier is None:
            raise QuantityUnitUnknown(f"{broker} quantity unit for {key} is not verified")
        return quantity * mapped.qty_multiplier


def load(directory: Path | str | None = None, *, data_dir: Path | str | None = None) -> InstrumentMaster:
    import duckdb

    if directory is None:
        directory = current_dir(data_dir or os.environ.get("DATA_DIR", "data"))
        if directory is None:
            raise FileNotFoundError("No instrument files yet; run an instrument refresh first.")
    directory = Path(directory)
    con = duckdb.connect()
    try:
        columns = ", ".join(INSTRUMENT_COLUMNS)
        rows = con.execute(f"SELECT {columns} FROM read_parquet(?)", [str(directory / INSTRUMENTS_FILE)])
        instruments = {row[0]: Instrument(*row) for row in rows.fetchall()}
        brokers = []
        for broker in BROKER_IDS:
            path = directory / symbols_file(broker)
            if not path.is_file():
                continue
            brokers.append(broker)
            result = con.execute(
                "SELECT key, symbol, token, exchange, lot_size, freeze_qty, qty_multiplier FROM read_parquet(?)",
                [str(path)],
            )
            for key, *values in result.fetchall():
                instrument = instruments.get(key)
                if instrument is not None:
                    instrument.brokers[broker] = BrokerSymbol(*values)
    finally:
        con.close()
    return InstrumentMaster(
        day=date.fromisoformat(directory.name),
        directory=directory,
        instruments=instruments,
        brokers=tuple(brokers),
    )
