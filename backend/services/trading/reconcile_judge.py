from __future__ import annotations

from decimal import Decimal

from core.catalog.lots import display_root, lot_value

from ...schemas.reconcile import BrokerPositionOut, CarrySource, CheckOut, LineOut, LineStatus, OursOut
from .reconcile_lines import History, Line
from .reconcile_values import _clock, _signed, number, text

RANK: dict[str, int] = {
    "legs": 0,
    "missing": 1,
    "not_ours": 2,
    "qty": 3,
    "order": 4,
    "avg": 5,
    "pnl": 6,
    "unit": 7,
    "history": 8,
    "carried": 9,
    "match": 10,
}
LIFETIME_REALISED = frozenset({"delta"})
MONEY_TOLERANCE = {"INR": Decimal("1"), "USD": Decimal("0.01")}
DEFAULT_TICK = Decimal("0.05")


def _judge(
    slot: Line,
    broker: str,
    positions_compared: bool,
    value_point: Decimal | None,
    history: History | None = None,
) -> LineOut:
    tick = slot.tick or DEFAULT_TICK
    unit = "broker" if "broker" in slot.units else next(iter(sorted(slot.units)), "lots")
    position = slot.position
    checks: list[CheckOut] = []
    if value_point is None:
        segment = (slot.instrument_key or "").partition(":")[0]
        lot = lot_value(segment, display_root(slot.name), slot.lot_size or 1)
        value_point = Decimal(lot) if unit == "lots" else Decimal(1)

    ours = slot.ours
    buy_avg, sell_avg = ours.buy.avg(), ours.sell.avg()
    matched = min(ours.buy.qty, ours.sell.qty)
    realised = None
    if matched and buy_avg is not None and sell_avg is not None:
        realised = (sell_avg - buy_avg) * matched * value_point
    elif matched == 0:
        realised = Decimal(0)

    carried: int | None
    carried_source: CarrySource | None
    if positions_compared:
        broker_net = int(position.get("net_qty") or 0) if position else 0
        overnight = position.get("overnight_qty") if position else None
        if overnight is not None:
            carried, carried_source = int(overnight), "broker"
        elif history is not None:
            carried, carried_source = None, None
        elif position:
            carried, carried_source = broker_net - slot.book.net(), "order_book"
        else:
            carried, carried_source = 0, None
    else:
        broker_net = slot.book.net()
        carried, carried_source = 0, None
    if carried == 0 and carried_source == "order_book":
        carried_source = None
    today_net = None if carried is None or history is not None else broker_net - carried
    checks.extend(slot.extra)

    for pair in slot.pairs:
        if pair.kind == "missing":
            checks.append(
                CheckOut(
                    kind="missing",
                    text=f"Our order {pair.ours.client_id if pair.ours else ''} isn't in the broker's book",
                )
            )
        elif pair.kind == "differs":
            checks.append(
                CheckOut(
                    kind="avg" if all(item.startswith("Average") for item in pair.problems) else "order",
                    text=f"Order {pair.broker.order_id if pair.broker else ''}: {'; '.join(pair.problems)}",
                )
            )
        elif pair.kind in ("not_ours", "tagged") and pair.problems and pair.broker is not None:
            checks.append(
                CheckOut(
                    kind="not_ours",
                    text=f"{pair.problems[0]}: {pair.broker.side} {pair.broker.filled_qty}/{pair.broker.quantity} "
                    f"(order {pair.broker.order_id}, {pair.broker.status})",
                )
            )

    realised_note = None
    if unit == "broker":
        checks.append(CheckOut(kind="unit", text="The broker's quantity unit is unknown: compare by hand"))
    else:
        if today_net is not None and today_net != ours.net():
            label = "Today at the broker" if carried else "Broker"
            checks.append(
                CheckOut(kind="qty", text=f"{label} {_signed(today_net)}, ours {_signed(ours.net())}")
            )
        no_carry = carried == 0
        if positions_compared and position and no_carry:
            for side, mine in (("buy", ours.buy), ("sell", ours.sell)):
                theirs = position.get(f"{side}_qty")
                if theirs is not None and int(theirs) != mine.qty:
                    checks.append(
                        CheckOut(kind="qty", text=f"{side.title()} qty: broker {theirs}, ours {mine.qty}")
                    )
        sides: list[tuple[str, Decimal | None, Decimal | None]] = []
        if positions_compared and position and no_carry:
            for side, mine in (("buy", ours.buy), ("sell", ours.sell)):
                if mine.qty:
                    sides.append((side, number(position.get(f"{side}_avg")), mine.avg()))
            if all(theirs is None for _, theirs, _ in sides) and broker_net and broker_net == ours.net():
                side = "buy" if broker_net > 0 else "sell"
                sides = [
                    (
                        f"{side} (net)",
                        number(position.get("net_avg")),
                        buy_avg if broker_net > 0 else sell_avg,
                    )
                ]
        elif not positions_compared:
            for side, theirs_fills, mine in (
                ("buy", slot.book.buy, ours.buy),
                ("sell", slot.book.sell, ours.sell),
            ):
                if mine.qty and theirs_fills.qty:
                    sides.append((side, theirs_fills.avg(), mine.avg()))
        for side, theirs, mine in sides:
            if theirs is not None and mine is not None and abs(theirs - mine) > tick:
                checks.append(
                    CheckOut(
                        kind="avg",
                        text=f"{side.capitalize()} avg: broker {text(theirs)}, ours {text(mine.quantize(Decimal('0.0001')))}",
                    )
                )
        broker_realised = number(position.get("realised_pnl")) if position else None
        if not positions_compared:
            realised_note = "The broker's positions cover today only"
        elif carried:
            realised_note = "Realised P&L isn't compared for a position carried from before today"
        elif broker in LIFETIME_REALISED:
            realised_note = "The broker's realised P&L covers the position's life, not today"
        elif broker_realised is None:
            realised_note = "The broker doesn't report realised P&L" if position else None
        elif broker_net or ours.net():
            realised_note = (
                "Realised P&L is compared once the position is flat: while it's open, how much is "
                "booked depends on the broker's cost method"
            )
        elif realised is not None:
            tolerance = max(MONEY_TOLERANCE.get(slot.currency, Decimal("1")), tick * matched * value_point)
            if abs(broker_realised - realised) > tolerance:
                checks.append(
                    CheckOut(
                        kind="pnl",
                        text=f"Realised: broker {text(broker_realised, slot.currency)}, ours {text(realised, slot.currency)}",
                    )
                )

    status: LineStatus = "match"
    for check in checks:
        if RANK[check.kind] < RANK[status]:
            status = check.kind
    if history is not None and history.placed is not None:
        checks.append(
            CheckOut(
                kind="history",
                text=f"The broker's order history (its last {history.cap} orders) starts at "
                f"{_clock(history.placed)} IST, after the day began: fills before then aren't listed, so "
                "today's broker figures and the carry from earlier days aren't worked out",
            )
        )
        if status == "match":
            status = "history"
    if status == "match" and carried:
        status = "carried"
    if carried:
        checks.append(
            CheckOut(
                kind="carried",
                text=f"Carried from before today: {_signed(carried)}"
                + (
                    " (the broker's overnight quantity)"
                    if carried_source == "broker"
                    else " (net minus today's order book)"
                ),
            )
        )

    broker_position = None
    if position:
        broker_position = BrokerPositionOut(
            net_qty=int(position.get("net_qty") or 0),
            buy_qty=position.get("buy_qty"),
            sell_qty=position.get("sell_qty"),
            buy_avg=position.get("buy_avg"),
            sell_avg=position.get("sell_avg"),
            net_avg=position.get("net_avg"),
            overnight_qty=position.get("overnight_qty"),
            last_price=position.get("last_price"),
            realised_pnl=position.get("realised_pnl"),
            unrealised_pnl=position.get("unrealised_pnl"),
        )
    rank = {
        "missing": 0,
        "differs": 1,
        "not_ours": 2,
        "tagged": 3,
        "beyond_book": 4,
        "not_sent": 5,
        "match": 6,
    }
    pairs = sorted(
        slot.pairs,
        key=lambda pair: (
            (pair.broker.placed_at if pair.broker else None)
            or (pair.ours.placed_at if pair.ours else None)
            or "",
            rank[pair.kind],
        ),
    )
    return LineOut(
        key=f"{slot.key}|{slot.product or ''}",
        instrument_key=slot.instrument_key,
        name=slot.name or slot.key,
        product=slot.product,
        currency=slot.currency,
        quantity_unit=unit,
        tick_size=text(tick) or "0.05",
        status=status,
        checks=checks,
        broker=broker_position,
        broker_today=slot.book.out(),
        carried_qty=carried,
        carried_source=carried_source,
        ours=OursOut(
            **ours.out().model_dump(),
            realised_pnl=text(realised, slot.currency) if realised is not None else None,
        ),
        legs_qty=slot.legs,
        legs=slot.holdings,
        holding=slot.holding,
        realised_note=realised_note,
        orders=pairs,
    )
