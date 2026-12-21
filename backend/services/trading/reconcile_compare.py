from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from ...schemas.reconcile import (
    BrokerOrderOut,
    CheckOut,
    Holding,
    LegHoldingOut,
    OurOrderOut,
    PairKind,
    PairOut,
    ReconcileOut,
)
from .reconcile_judge import DEFAULT_TICK, RANK, _judge
from .reconcile_lines import Line, history_of
from .reconcile_values import _signed, instant, ist_day, moment, number, text

PROBLEMS = frozenset({"legs", "missing", "not_ours", "qty", "order", "avg", "pnl"})
STOPS = frozenset({"SL", "SL_M"})
POSITION_SETTLE = timedelta(seconds=10)
LIVE = frozenset({"PENDING"})


def _our_out(order: dict, child: dict) -> OurOrderOut:
    return OurOrderOut(
        intent_id=order["intent_id"],
        client_id=child["client_id"],
        seq=int(child.get("seq") or 1),
        strategy_id=order.get("strategy_id"),
        strategy_name=order.get("strategy_name"),
        leg_uid=order.get("leg_uid"),
        leg=order.get("leg"),
        source=order.get("source"),
        side=order["side"],
        order_type=child.get("order_type") or order.get("order_type"),
        quantity=int(child.get("quantity") or 0),
        filled_qty=int(child.get("filled_qty") or 0),
        price=child.get("price"),
        average_price=child.get("average_price")
        or (order.get("average_price") if child.get("filled_qty") else None),
        status=child.get("status") or "PENDING",
        broker_status=child.get("broker_status"),
        broker_order_id=child.get("broker_order_id"),
        exchange_order_id=child.get("exchange_order_id"),
        placed_at=moment(child.get("placed_at")),
        exchange_at=moment(child.get("exchange_at")),
    )


def _broker_out(row: dict) -> BrokerOrderOut:
    return BrokerOrderOut(
        order_id=str(row.get("order_id")),
        exchange_order_id=row.get("exchange_order_id"),
        client_id=row.get("client_id"),
        placed_by_volrix=bool(row.get("placed_by_volrix")),
        side=row.get("side"),
        order_type=row.get("order_type"),
        quantity=int(row.get("quantity") or 0),
        filled_qty=int(row.get("filled_qty") or 0),
        price=row.get("price"),
        average_price=row.get("average_price"),
        status=str(row.get("status") or "PENDING"),
        broker_status=row.get("broker_status"),
        message=row.get("message"),
        placed_at=row.get("placed_at"),
        exchange_at=row.get("exchange_at"),
    )


def _compare_pair(ours: OurOrderOut, broker: BrokerOrderOut, tick: Decimal) -> list[str]:
    problems: list[str] = []
    if (broker.side or "").upper() != ours.side.upper():
        problems.append(f"Side: broker {broker.side}, ours {ours.side}")
    if broker.status != ours.status:
        problems.append(f"Status: broker {broker.status}, ours {ours.status}")
    if broker.filled_qty != ours.filled_qty:
        problems.append(f"Filled: broker {broker.filled_qty}, ours {ours.filled_qty}")
    theirs, mine = number(broker.average_price), number(ours.average_price)
    if (
        broker.filled_qty
        and ours.filled_qty
        and theirs is not None
        and mine is not None
        and abs(theirs - mine) > tick
    ):
        problems.append(f"Average: broker {text(theirs)}, ours {text(mine)}")
    return problems


def _position_key(row: dict, alias: Mapping[tuple[str, str], str]) -> str:
    instrument = row.get("instrument") or {}
    if instrument.get("key"):
        return str(instrument["key"])
    ref = row.get("broker_instrument") or {}
    pair = (str(ref.get("exchange") or ""), str(ref.get("symbol") or ""))
    return alias.get(pair) or f"broker:{pair[0]}:{pair[1]}"


def _ref(row: dict) -> tuple[str, str]:
    ref = row.get("broker_instrument") or {}
    return (str(ref.get("exchange") or ""), str(ref.get("symbol") or ""))


def _settling(orders: list[dict], key: str, fetched_at: Any) -> bool:
    read = instant(fetched_at)
    for order in orders:
        if str(order.get("instrument")) != key:
            continue
        for child in order.get("children") or []:
            status = child.get("status") or "PENDING"
            kind = child.get("order_type") or order.get("order_type")
            if status == "PENDING" and kind not in STOPS and (child.get("broker_order_id") or child.get("filled_qty")):
                return True
            done = instant(child.get("exchange_at"))
            if (
                read is not None
                and read.tzinfo is not None
                and done is not None
                and done.tzinfo is not None
                and int(child.get("filled_qty") or 0)
                and read - POSITION_SETTLE < done <= read + POSITION_SETTLE
            ):
                return True
    return False


def _check_holdings(
    lines: Mapping[tuple[str, str | None], Line],
    legs: Mapping[tuple[str, str | None], int],
    ours: list[dict],
    fetched_at: Any,
) -> None:
    by_key: dict[str, list[Line]] = {}
    for (key, _), slot in lines.items():
        by_key.setdefault(key, []).append(slot)
    for key, slots in by_key.items():
        if any("broker" in slot.units for slot in slots):
            continue
        held = [qty for (k, _), qty in legs.items() if k == key]
        legs_net = sum(held)
        broker_net = sum(int(slot.position.get("net_qty") or 0) for slot in slots if slot.position)
        if not legs_net and not broker_net:
            verdict: Holding | None = None
        elif legs_net == broker_net:
            verdict = "match"
        elif not legs_net and not held:
            verdict = "broker_only"
        elif not broker_net:
            verdict = "volrix_only"
        else:
            verdict = "differs"
        for slot in slots:
            slot.holding = verdict
        if not held or legs_net == broker_net or _settling(ours, key, fetched_at):
            continue
        target = next((slot for slot in slots if slot.legs is not None), slots[0])
        if broker_net:
            note = f"Open legs hold {_signed(legs_net)}, the broker's position is {_signed(broker_net)}"
        else:
            note = (
                f"Open legs hold {_signed(legs_net)} but the broker shows no position: if it was closed at the "
                "broker (by hand, an auto square-off or a liquidation), Mark flat on the leg"
            )
        target.extra.append(CheckOut(kind="legs", text=note))


def reconcile(
    *,
    account: Mapping[str, Any],
    positions: list[dict] | None,
    orders: list[dict],
    ours: list[dict],
    day: date,
    today: date,
    legs: Mapping[tuple[str, str | None], int] | None = None,
    holdings: Mapping[tuple[str, str | None], list[LegHoldingOut]] | None = None,
    value_points: Mapping[str, Decimal] | None = None,
) -> ReconcileOut:
    broker = str(account.get("broker") or "")
    legs = legs or {}
    holdings = holdings or {}
    value_points = value_points or {}
    positions_compared = positions is not None and day == today
    lines: dict[tuple[str, str | None], Line] = {}

    def line(key: str, product: str | None) -> Line:
        slot = lines.get((key, product))
        if slot is None:
            slot = lines[(key, product)] = Line(key=key, product=product)
        return slot

    def describe(slot: Line, row: dict) -> None:
        instrument = row.get("instrument") or {}
        if instrument.get("key") and slot.instrument_key is None:
            slot.instrument_key = instrument["key"]
        if slot.name is None:
            slot.name = (
                instrument.get("display_name")
                or instrument.get("symbol")
                or (row.get("broker_instrument") or {}).get("symbol")
            )
        if slot.tick is None:
            slot.tick = number(instrument.get("tick_size"))
        if slot.lot_size is None and instrument.get("lot_size"):
            slot.lot_size = int(instrument["lot_size"])
        if row.get("currency"):
            slot.currency = str(row["currency"])
        if row.get("quantity_unit"):
            slot.units.add(str(row["quantity_unit"]))

    by_broker_id: dict[str, tuple[dict, dict]] = {}
    by_client_id: dict[str, tuple[dict, dict]] = {}
    for order in ours:
        for child in order.get("children") or []:
            if child.get("broker_order_id"):
                by_broker_id[str(child["broker_order_id"])] = (order, child)
            by_client_id[str(child["client_id"]).lower()] = (order, child)

    history = history_of(broker, orders)
    covered = history.covers(day)
    day_rows = [row for row in orders if (ist_day(row.get("placed_at")) or today) == day]
    paired: set[str] = set()
    alias: dict[tuple[str, str], str] = {}
    matches: list[tuple[dict, tuple[dict, dict] | None]] = []
    for row in day_rows:
        found = by_broker_id.get(str(row.get("order_id")))
        if found is None and row.get("client_id"):
            found = by_client_id.get(str(row["client_id"]).strip().lower())
        if found is not None and _ref(row) != ("", ""):
            alias[_ref(row)] = str(found[0]["instrument"])
        matches.append((row, found))
    for row, found in matches:
        theirs = _broker_out(row)
        qty, price = theirs.filled_qty, number(theirs.average_price)
        if found is None:
            key = _position_key(row, alias)
            slot = line(key, row.get("product"))
            describe(slot, row)
            slot.book.add(theirs.side, qty, price)
            kind: PairKind = "tagged" if theirs.placed_by_volrix else "not_ours"
            problems = []
            if theirs.filled_qty or theirs.status in LIVE:
                problems.append(
                    "Placed by Volrix outside the order engine (a test order or another install)"
                    if kind == "tagged"
                    else "Placed outside this app"
                )
            slot.pairs.append(PairOut(kind=kind, problems=problems, ours=None, broker=theirs))
            continue
        order, child = found
        paired.add(str(child["client_id"]))
        key = str(order["instrument"])
        slot = line(key, row.get("product") or order.get("product"))
        describe(slot, row)
        slot.instrument_key = key
        if order.get("instrument_name"):
            slot.name = order["instrument_name"]
        slot.book.add(theirs.side, qty, price)
        mine = _our_out(order, child)
        slot.ours.add(mine.side, mine.filled_qty, number(mine.average_price))
        problems = _compare_pair(mine, theirs, slot.tick or DEFAULT_TICK)
        slot.pairs.append(
            PairOut(kind="differs" if problems else "match", problems=problems, ours=mine, broker=theirs)
        )

    for order in ours:
        for child in order.get("children") or []:
            if str(child["client_id"]) in paired:
                continue
            key = str(order["instrument"])
            slot = lines.get((key, order.get("product")))
            if slot is None:
                slot = next((s for (k, _), s in lines.items() if k == key), None) or line(
                    key, order.get("product")
                )
            slot.instrument_key = key
            slot.name = slot.name or order.get("instrument_name") or key
            if slot.lot_size is None and order.get("lot_size"):
                slot.lot_size = int(order["lot_size"])
            if order.get("quantity_unit"):
                slot.units.add(str(order["quantity_unit"]))
            mine = _our_out(order, child)
            slot.ours.add(mine.side, mine.filled_qty, number(mine.average_price))
            if not mine.broker_order_id and not mine.filled_qty:
                slot.pairs.append(PairOut(kind="not_sent", problems=[], ours=mine, broker=None))
                continue
            beyond = history.beyond(mine)
            slot.pairs.append(
                PairOut(
                    kind="beyond_book" if beyond else "missing",
                    problems=[] if beyond else ["Not in the broker's order book"],
                    ours=mine,
                    broker=None,
                )
            )

    if positions_compared:
        for row in positions or []:
            key = _position_key(row, alias)
            product = row.get("product")
            slot = line(key, product)
            describe(slot, row)
            if slot.position is None:
                slot.position = dict(row)
            else:
                merged = slot.position
                merged["net_qty"] = int(merged.get("net_qty") or 0) + int(row.get("net_qty") or 0)

    def leg_slot(key: str, product: str | None) -> Line:
        slot = lines.get((key, product))
        if slot is None:
            slot = next((s for (k, _), s in lines.items() if k == key), None)
        if slot is None:
            slot = line(key, product)
            slot.instrument_key = key
            slot.name = key
        return slot

    for (key, product), qty in legs.items():
        slot = leg_slot(key, product)
        slot.legs = (slot.legs or 0) + qty
    for (key, product), held in holdings.items():
        slot = leg_slot(key, product)
        slot.holdings.extend(held)
        if slot.name == key:
            slot.name = next((item.symbol for item in held if item.symbol), key)

    if positions_compared:
        _check_holdings(lines, legs, ours, account.get("fetched_at"))

    out_lines = [
        _judge(
            slot,
            broker,
            positions_compared,
            value_points.get(slot.instrument_key or ""),
            None if covered else history,
        )
        for slot in lines.values()
    ]
    out_lines.sort(key=lambda item: (RANK[item.status], item.name, item.product or ""))
    counts: dict[str, int] = {}
    for item in out_lines:
        counts[item.status] = counts.get(item.status, 0) + 1
    return ReconcileOut(
        account_id=int(account["account_id"]),
        label=str(account.get("label") or ""),
        broker=broker,
        broker_name=str(account.get("broker_name") or broker),
        state=str(account.get("state") or "ok"),
        error=account.get("error"),
        fetched_at=account.get("fetched_at"),
        day=day,
        positions_compared=positions_compared,
        history_from=history.placed if history.capped else None,
        history_covers_day=covered,
        problems=sum(1 for item in out_lines if item.status in PROBLEMS),
        counts=counts,
        lines=out_lines,
    )
