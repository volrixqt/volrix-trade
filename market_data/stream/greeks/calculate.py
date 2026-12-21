from __future__ import annotations

import time
from datetime import date

import numpy as np

from core.greeks import rules, wire
from core.greeks.book import Book, ContractRow
from core.marketdata.codec import CANDLE_OI
from core.marketdata.plan import StreamPlan
from core.marketdata.ticks import SEGMENT_EXCHANGE, split_key
from core.scheduling.market_calendar import Calendar


def contains(sorted_ids: np.ndarray, ids: np.ndarray) -> np.ndarray:
    if not sorted_ids.size or not ids.size:
        return np.zeros(ids.size, dtype=bool)
    at = np.minimum(np.searchsorted(sorted_ids, ids), sorted_ids.size - 1)
    return sorted_ids[at] == ids


def columns(candles: np.ndarray) -> tuple[np.ndarray, ...]:
    oi = np.where(candles["flags"] & CANDLE_OI, candles["oi"], np.nan)
    return wire.candle_ids(candles), candles["open"], candles["close"], candles["volume"], oi


def contract_rows(plan: StreamPlan) -> tuple[dict[str, list[ContractRow]], dict[str, dict]]:
    rows: dict[str, list[ContractRow]] = {}
    for item in plan.instruments:
        contract = item.contract
        if contract is None:
            continue
        segment = split_key(item.key)[0]
        if segment not in rules.OPTION_SEGMENTS:
            continue
        try:
            expiry = date.fromisoformat(contract.expiry)
        except ValueError:
            continue
        rows.setdefault(SEGMENT_EXCHANGE[segment], []).append(
            ContractRow(
                item.key,
                segment,
                contract.name,
                contract.kind,
                expiry,
                contract.strike,
                contract.expires_at,
                contract.contract_value,
            )
        )
    spots: dict[str, dict] = {}
    for name, key in plan.spots.items():
        segment, _, underlying = name.partition("|")
        exchange = SEGMENT_EXCHANGE.get(segment)
        if exchange is not None and underlying:
            spots.setdefault(exchange, {})[(segment, underlying)] = key
    return rows, spots


def warm_up() -> None:
    from core.greeks import engine, mcx

    mcx.warm_up()
    engine.warm_up()


def prepare(book: Book, minute: int, candles: np.ndarray):
    started = time.perf_counter()
    prepared = book.prepare(minute, *columns(candles))
    return prepared, (time.perf_counter() - started) * 1000


def solve(book: Book, prepared):
    started = time.perf_counter()
    result = book.solve(prepared)
    records = wire.records(result)
    valid = int(np.isfinite(result.greeks.iv).sum())
    return records, result.straddles, valid, (time.perf_counter() - started) * 1000, book.state()


def calculate(book: Book, minute: int, candles: np.ndarray):
    prepared, spent = prepare(book, minute, candles)
    records, straddles, valid, more, state = solve(book, prepared)
    return records, straddles, valid, spent + more, state


def calculate_live(book: Book, minute: int, candles: np.ndarray):
    prepared, spent = prepare(book, minute, candles)
    records, straddles, valid, more, state = solve(book, prepared)
    return prepared.straddles, records, straddles, valid, spent + more, state


def build(
    rows: list[ContractRow], spots: dict, day: date | None, calendar: Calendar, old: Book | None
) -> Book:
    book = Book(rows, calendar, spots=spots, day=day)
    if old is not None:
        book.adopt(old)
    return book
