from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from core.scheduling.market_calendar import IST

from ...database import performance as queries
from ...database.session import read_session, utcnow, write_session
from ...models import BrokerAccount, Leg, Order, Setting, StrategyTrade
from ..strategies.pnl import PAPER_BROKER, currency_of
from .charges import Fill, brokerage_charges, brokerage_plan, delta_charges, indian_charges

log = logging.getLogger("volrix.performance")

DIGITS = {"INR": 2, "USD": 8}
PRICE_TOLERANCE = {"INR": 0.005, "USD": 0.00005}
PNL_TOLERANCE = {"INR": 0.02, "USD": 0.0001}
LAST_BUILD_KEY = "performance_last_build"
SINCE_MARGIN = timedelta(minutes=10)
GONE = "The broker's book for that day is no longer available"
DELIVERY_PRODUCTS = frozenset({"DELIVERY", "CNC", "MTF"})


@dataclass
class BuildResult:
    built: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: list[dict[str, Any]] = field(default_factory=list)
    mismatches: int = 0
    broker_checked: int = 0

    def summary(self) -> dict[str, Any]:
        return {
            "built": self.built,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "skipped": len(self.skipped),
            "mismatches": self.mismatches,
            "broker_checked": self.broker_checked,
        }


def number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def instant(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)


def ist_date(value: datetime) -> date:
    return value.astimezone(IST).date()


def _expiry(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _filled_orders(account: dict[str, Any], side: str) -> list[dict[str, Any]]:
    return [
        order
        for order in account.get("orders") or []
        if isinstance(order, dict)
        and str(order.get("side") or "").lower() == side
        and (number(order.get("filled")) or 0) > 0
    ]


def _times(orders: list[dict[str, Any]]) -> list[datetime]:
    out = []
    for order in orders:
        moment = instant(order.get("updated_at") or order.get("sent_at"))
        if moment is not None:
            out.append(moment)
    return out


def _weighted(orders: list[dict[str, Any]]) -> float | None:
    lots = sum(number(order.get("filled")) or 0 for order in orders)
    if lots <= 0:
        return None
    value = sum((number(order.get("filled")) or 0) * (number(order.get("average_price")) or 0) for order in orders)
    return value / lots


def flat(account: dict[str, Any]) -> bool:
    entered = number(account.get("entered")) or 0.0
    exited = number(account.get("exited")) or 0.0
    return entered > 0 and abs(entered - exited) < 1e-9


def plan_trade(
    leg: Leg,
    snapshot: dict[str, Any],
    account: dict[str, Any],
    broker_account: BrokerAccount | None,
    our_orders: dict[str, Order],
    child_counts: dict[str, int],
) -> tuple[dict[str, Any] | None, str | None]:
    account_id = int(account.get("account_id"))
    if not flat(account):
        return None, "The account isn't flat."
    entry_side = "sell" if str(snapshot.get("side") or "").lower() == "sell" else "buy"
    exit_side = "buy" if entry_side == "sell" else "sell"
    entries, exits = _filled_orders(account, entry_side), _filled_orders(account, exit_side)
    entry_avg, exit_avg = number(account.get("entry_avg")), number(account.get("exit_avg"))
    if entry_avg is None or exit_avg is None:
        return None, "No exit price: enter it under Unattended trades." if entry_avg is not None else "No entry price."
    currency = currency_of(snapshot)
    digits = DIGITS[currency]
    lots = number(account.get("entered")) or 0.0
    lot_size = number(snapshot.get("lot_size")) or 1.0
    qty = lots * lot_size
    sign = -1 if entry_side == "sell" else 1
    gross = round(sign * (exit_avg - entry_avg) * qty, digits)
    entry_times, exit_times = _times(entries), _times(exits)
    entry_at = min(entry_times) if entry_times else instant(snapshot.get("entry_at"))
    exit_at = max(exit_times) if exit_times else instant(snapshot.get("exit_at"))
    if entry_at is None or exit_at is None:
        return None, "Entry or exit time missing."
    instrument = str(snapshot.get("instrument") or leg.instrument)
    exchange = instrument.split(":")[0]
    segment = snapshot.get("segment")
    product = str((snapshot.get("execution") or {}).get("product") or "").upper() or None
    entry_date, exit_date = ist_date(entry_at), ist_date(exit_at)

    def fill(side: str, orders: list[dict[str, Any]], price: float) -> Fill:
        count = sum(max(child_counts.get(str(order.get("intent_id")), 0), 1) for order in orders)
        return Fill(side, price, qty, lots, count or 1)

    entry_fill, exit_fill = fill(entry_side, entries, entry_avg), fill(exit_side, exits, exit_avg)
    broker = broker_account.broker if broker_account else None
    if exchange.startswith("DELTA"):
        spot = number(snapshot.get("entry_spot"))
        exit_spot = number(snapshot.get("exit_spot"))
        charges = delta_charges(segment, entry_fill, exit_fill, spot, spot if exit_spot is None else exit_spot)
        if str(segment or "").upper() == "OPT":
            charges["estimated"] = True
    else:
        delivery = product in DELIVERY_PRODUCTS or (str(segment or "").upper() not in ("OPT", "FUT") and entry_date != exit_date)
        plan = brokerage_plan(broker_account.settings if broker_account else None, broker)
        charges = indian_charges(exchange, segment, delivery, entry_fill, exit_fill, plan)
    transaction = float(charges["transactionCost"])
    brokerage = float(charges["brokerage"])
    net = round(gross - transaction - brokerage, digits)
    intents = [str(order.get("intent_id")) for order in entries + exits if order.get("intent_id")]
    checks = _internal_checks(account, entries, exits, our_orders, currency, gross, leg.mode == "paper")
    return (
        {
            "leg_uid": leg.uid,
            "leg_version": leg.version,
            "account_id": account_id,
            "strategy_id": int(leg.strategy_id) if str(leg.strategy_id).isdigit() else 0,
            "strategy_name": str(snapshot.get("strategy_name") or "")[:80],
            "run_id": leg.run_id,
            "leg_id": leg.leg_id,
            "leg_name": snapshot.get("name") or snapshot.get("display"),
            "cycle": leg.cycle,
            "mode": "paper" if broker == PAPER_BROKER or leg.mode == "paper" else "live",
            "broker": broker,
            "instrument": instrument,
            "exchange": exchange,
            "symbol": snapshot.get("symbol"),
            "display": snapshot.get("display"),
            "segment": segment,
            "option_type": snapshot.get("option_type"),
            "strike": number(snapshot.get("strike")),
            "expiry": _expiry(snapshot.get("expiry")),
            "product": product,
            "currency": currency,
            "side": entry_side,
            "lots": lots,
            "lot_size": lot_size,
            "qty": qty,
            "entry_at": entry_at,
            "exit_at": exit_at,
            "entry_date": entry_date,
            "exit_date": exit_date,
            "entry_price": entry_avg,
            "exit_price": exit_avg,
            "entry_reference": number(snapshot.get("entry_price")),
            "exit_reference": number(snapshot.get("exit_price")),
            "gross_pnl": gross,
            "transaction_cost": transaction,
            "brokerage": brokerage,
            "brokerage_gst": float(charges["brokerageGst"]),
            "net_pnl": net,
            "charges": charges,
            "orders": int(charges["orders"]),
            "exit_reason": snapshot.get("exit_reason"),
            "exit_remark": snapshot.get("exit_remark"),
            "tag": snapshot.get("tag") or None,
            "intents": intents,
            "recon": {"checks": checks, "broker": {"state": "pending"}},
        },
        None,
    )


def _internal_checks(
    account: dict[str, Any],
    entries: list[dict[str, Any]],
    exits: list[dict[str, Any]],
    our_orders: dict[str, Order],
    currency: str,
    gross: float,
    simulated: bool = False,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    tolerance = PRICE_TOLERANCE[currency]
    for name, orders, lots_key, avg_key in (
        ("entry", entries, "entered", "entry_avg"),
        ("exit", exits, "exited", "exit_avg"),
    ):
        filled = sum(number(order.get("filled")) or 0 for order in orders)
        lots = number(account.get(lots_key)) or 0
        if abs(filled - lots) > 1e-9:
            checks.append({"kind": "fills", "ok": False, "text": f"{name} orders filled {filled:g} lots; the leg says {lots:g}"})
        weighted = _weighted(orders)
        average = number(account.get(avg_key))
        if weighted is not None and average is not None and abs(weighted - average) > max(tolerance, abs(average) * 1e-9):
            checks.append(
                {"kind": "average", "ok": False, "text": f"{name} fills average {weighted:g}; the leg says {average:g}"}
            )
        for order in orders:
            if order.get("manual"):
                notes.append({"kind": "manual", "ok": True, "text": f"exit of {number(order.get('filled')) or 0:g} lots entered by hand"})
                continue
            intent = str(order.get("intent_id") or "")
            row = our_orders.get(intent)
            if row is None:
                if simulated:
                    notes.append({"kind": "simulated", "ok": True, "text": f"order {intent} was filled by the old paper simulator"})
                else:
                    checks.append({"kind": "order", "ok": False, "text": f"order {intent} isn't in the order book"})
                continue
            leg_filled = number(order.get("filled")) or 0
            if abs((row.filled_qty or 0) - leg_filled) > 1e-9:
                checks.append(
                    {
                        "kind": "order",
                        "ok": False,
                        "text": f"order {intent}: engine filled {row.filled_qty}, the leg says {leg_filled:g}",
                    }
                )
            ours, leg_avg = number(row.average_price), number(order.get("average_price"))
            if ours is not None and leg_avg is not None and abs(ours - leg_avg) > max(tolerance, abs(ours) * 1e-9):
                checks.append(
                    {"kind": "order", "ok": False, "text": f"order {intent}: engine average {ours:g}, the leg says {leg_avg:g}"}
                )
    recorded = number(account.get("pnl"))
    if recorded is not None and abs(recorded - gross) > PNL_TOLERANCE[currency]:
        checks.append({"kind": "pnl", "ok": False, "text": f"P&L from fills {gross:g}; the leg recorded {recorded:g}"})
    if not checks:
        checks.append({"kind": "internal", "ok": True, "text": "Leg fills match the engine's orders"})
    return checks + notes


def recon_status(recon: dict[str, Any]) -> str:
    if any(not check.get("ok") for check in recon.get("checks") or []):
        return "mismatch"
    if recon.get("manual"):
        return "manual"
    broker = (recon.get("broker") or {}).get("state")
    if broker == "mismatch":
        return "mismatch"
    if broker == "match":
        return "matched"
    return "checked"


async def _broker_checks(
    app: Any, db: AsyncSession, rows: list[dict[str, Any]], today: date, accounts: dict[int, BrokerAccount]
) -> int:
    from ..trading.reconcile import _reconcile

    wanted = sorted({row["account_id"] for row in rows if row["mode"] == "live" and row["exit_date"] == today})
    if app is None or not wanted:
        for row in rows:
            if (row["recon"].get("broker") or {}).get("state") == "pending":
                row["recon"] = {**row["recon"], "broker": {"state": "unavailable", "text": GONE}}
        return 0
    chosen = [accounts[account_id] for account_id in wanted if account_id in accounts]
    try:
        async with write_session(db) as session:
            results = await _reconcile(SimpleNamespace(app=app, state=app.state), session, chosen, today, 5000)
    except Exception:
        log.warning("Couldn't read the brokers' books for the trade check", exc_info=True)
        results = []
    pairs: dict[int, dict[str, list[dict[str, Any]]]] = {}
    states: dict[int, tuple[str, str | None]] = {}
    for result in results:
        states[result.account_id] = (result.state, result.error)
        by_intent = pairs.setdefault(result.account_id, {})
        for line in result.lines:
            for pair in line.orders:
                if pair.ours is not None:
                    by_intent.setdefault(pair.ours.intent_id, []).append(
                        {"kind": pair.kind, "problems": pair.problems}
                    )
    checked = 0
    for row in rows:
        if (row["recon"].get("broker") or {}).get("state") != "pending":
            continue
        if row["mode"] != "live" or row["exit_date"] != today:
            row["recon"] = {**row["recon"], "broker": {"state": "unavailable", "text": GONE}}
            continue
        state, error = states.get(row["account_id"], ("error", "No answer from the broker"))
        if state != "ok":
            row["recon"] = {**row["recon"], "broker": {"state": "unavailable", "text": error or state}}
            continue
        found = pairs.get(row["account_id"], {})
        problems = []
        for intent in row["intents"]:
            matched = found.get(intent)
            if not matched:
                if row["entry_date"] != today:
                    continue
                problems.append(f"{intent}: not in the broker's order book")
                continue
            for pair in matched:
                if pair["kind"] not in ("match", "tagged"):
                    problems.append(f"{intent}: {pair['kind']} {', '.join(pair['problems'])}".strip())
        checked += 1
        row["recon"] = {
            **row["recon"],
            "broker": {"state": "mismatch", "problems": problems}
            if problems
            else {"state": "match", "text": "Every order matches the broker's order book"},
        }
    return checked


@dataclass
class Draft:
    key: tuple[str, int]
    values: dict[str, Any]


async def build_trades(
    db: AsyncSession,
    app: Any = None,
    rebuild: bool = False,
    now: datetime | None = None,
) -> BuildResult:
    now = now or utcnow()
    today = ist_date(now)
    result = BuildResult()
    async with read_session(db) as reader:
        drafts, accounts = await _plan_build(reader, rebuild, now, today, result)
    rows = [draft.values for draft in drafts]
    result.broker_checked = await _broker_checks(app, db, rows, today, accounts)
    for row in rows:
        row["recon_status"] = recon_status(row["recon"])
        if row["recon_status"] == "mismatch":
            result.mismatches += 1
    await _write(db, drafts, now, result)
    return result


async def _since(db: AsyncSession) -> datetime | None:
    found = await last_build(db)
    at = instant(found.get("at")) if found else None
    return None if at is None else at - SINCE_MARGIN


async def _plan_build(
    db: AsyncSession, rebuild: bool, now: datetime, today: date, result: BuildResult
) -> tuple[list[Draft], dict[int, BrokerAccount]]:
    since = None if rebuild else await _since(db)
    if since is None:
        legs = list(await queries.final_legs(db))
    else:
        legs = list(await queries.final_legs_to_build(db, today, since))
    existing: dict[tuple[str, int], StrategyTrade] = {}
    for chunk in _chunks(sorted({leg.uid for leg in legs}), 500):
        for row in await queries.trades_of_legs(db, chunk):
            existing[(row.leg_uid, row.account_id)] = row
    accounts = {row.id: row for row in await queries.accounts(db)}
    wanted: list[tuple[Leg, dict[str, Any], dict[str, Any]]] = []
    for leg in legs:
        snapshot = leg.snapshot or {}
        for account in snapshot.get("accounts") or []:
            if not isinstance(account, dict) or (number(account.get("entered")) or 0) <= 0:
                continue
            try:
                key = (leg.uid, int(account.get("account_id")))
            except (TypeError, ValueError):
                continue
            row = existing.get(key)
            if row is not None and row.leg_version == leg.version and not rebuild:
                if (row.recon.get("broker") or {}).get("state") == "pending" or (
                    row.exit_date == today and (row.recon.get("broker") or {}).get("state") == "unavailable"
                ):
                    wanted.append((leg, snapshot, account))
                else:
                    result.unchanged += 1
                continue
            wanted.append((leg, snapshot, account))
    our_orders, child_counts = await order_lookups(db, [account for _, _, account in wanted])
    drafts: list[Draft] = []
    for leg, snapshot, account in wanted:
        account_id = int(account.get("account_id"))
        planned, reason = plan_trade(leg, snapshot, account, accounts.get(account_id), our_orders, child_counts)
        row = existing.get((leg.uid, account_id))
        if planned is None:
            if row is not None and row.recon.get("manual"):
                result.unchanged += 1
                continue
            result.skipped.append({"leg_uid": leg.uid, "account_id": account_id, "reason": reason})
            continue
        values = {**planned, "built_at": now}
        if row is None:
            result.built += 1
        else:
            same = row.leg_version == leg.version and not rebuild
            broker = row.recon.get("broker") if same else None
            if broker and broker.get("state") not in ("pending", "unavailable"):
                values["recon"] = {**values["recon"], "broker": broker}
            if same:
                result.unchanged += 1
            else:
                result.updated += 1
        drafts.append(Draft((leg.uid, account_id), values))
    return drafts, accounts


async def _write(db: AsyncSession, drafts: list[Draft], now: datetime, result: BuildResult) -> None:
    current: dict[tuple[str, int], StrategyTrade] = {}
    for chunk in _chunks(sorted({draft.key[0] for draft in drafts}), 500):
        for row in await queries.trades_of_legs(db, chunk):
            current[(row.leg_uid, row.account_id)] = row
    for draft in drafts:
        row = current.get(draft.key)
        if row is None:
            row = StrategyTrade(**draft.values)
            queries.add_trade(db, row)
            current[draft.key] = row
            continue
        for name, value in draft.values.items():
            setattr(row, name, value)
    await _remember(db, now, result)
    await db.commit()


def reprice_brokerage(row: StrategyTrade, plan: dict[str, Any]) -> bool:
    if row.exchange.startswith("DELTA"):
        return False
    charges = dict(row.charges or {})
    orders = int(charges.get("orders") or row.orders or 2)
    entry_orders = int(charges.get("entryOrders") or max(orders // 2, 1))
    exit_orders = int(charges.get("exitOrders") or max(orders - entry_orders, 1))
    exit_side = "buy" if row.side == "sell" else "sell"
    entry = Fill(row.side, row.entry_price, row.qty, row.lots, entry_orders)
    exit_ = Fill(exit_side, row.exit_price, row.qty, row.lots, exit_orders)
    fee, gst = brokerage_charges(entry, exit_, plan)
    if charges.get("plan") == plan and charges.get("brokerageFee") == fee:
        return False
    charges.update(brokerageFee=fee, brokerageGst=gst, brokerage=round(fee + gst, 2), plan=plan)
    row.charges = charges
    row.brokerage = round(fee + gst, 2)
    row.brokerage_gst = gst
    row.net_pnl = round(row.gross_pnl - row.transaction_cost - row.brokerage, DIGITS.get(row.currency, 2))
    return True


async def reprice_account(db: AsyncSession, account: BrokerAccount) -> int:
    plan = brokerage_plan(account.settings, account.broker)
    rows = await queries.trades_of_account(db, account.id)
    changed = sum(1 for row in rows if reprice_brokerage(row, plan))
    await db.commit()
    return changed


async def order_lookups(
    db: AsyncSession, accounts: list[dict[str, Any]]
) -> tuple[dict[str, Order], dict[str, int]]:
    intents = {
        str(order.get("intent_id"))
        for account in accounts
        for order in account.get("orders") or []
        if isinstance(order, dict) and order.get("intent_id")
    }
    our_orders: dict[str, Order] = {}
    child_counts: dict[str, int] = {}
    for chunk in _chunks(sorted(intents), 500):
        for order in await queries.orders_by_intent(db, chunk):
            our_orders[order.intent_id] = order
        counted = await queries.filled_child_counts(db, chunk)
        child_counts.update({intent: count for intent, count in counted.all()})
    return our_orders, child_counts


def _chunks(values: list[str], size: int):
    for start in range(0, len(values), size):
        yield values[start : start + size]


async def _remember(db: AsyncSession, now: datetime, result: BuildResult) -> None:
    value = json.dumps({"at": now.isoformat(), **result.summary(), "skipped_legs": result.skipped[:50]})
    row = await queries.setting_by_key(db, LAST_BUILD_KEY)
    if row is None:
        queries.add_setting(db, Setting(key=LAST_BUILD_KEY, value=value, updated_at=now))
    else:
        row.value = value
        row.updated_at = now


async def last_build(db: AsyncSession) -> dict[str, Any] | None:
    row = await queries.setting_by_key(db, LAST_BUILD_KEY)
    if row is None:
        return None
    try:
        return json.loads(row.value)
    except ValueError:
        return None
