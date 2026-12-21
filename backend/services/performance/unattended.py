from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...database import performance as queries
from ...database.session import utcnow
from ...models import Leg, StrategyTrade
from ..strategies.pnl import currency_of
from .build import flat, ist_date, number, order_lookups, plan_trade, recon_status

INTRADAY_PRODUCTS = frozenset({"INTRADAY", "MIS"})
SESSION_GRACE = timedelta(minutes=15)
RECENT_DAYS = 60


class UnattendedError(ValueError):
    pass


def _held(account: dict[str, Any]) -> float:
    return (number(account.get("entered")) or 0.0) - (number(account.get("exited")) or 0.0)


def _exit_fills(account: dict[str, Any], entry_side: str) -> list[dict[str, Any]]:
    exit_side = "BUY" if entry_side == "sell" else "SELL"
    return [
        order
        for order in account.get("orders") or []
        if isinstance(order, dict)
        and not order.get("manual")
        and str(order.get("side") or "").upper() == exit_side
        and (number(order.get("filled")) or 0) > 0
        and number(order.get("average_price")) is not None
    ]


def _entry_side(snapshot: dict[str, Any]) -> str:
    return "sell" if str(snapshot.get("side") or "").lower() == "sell" else "buy"


def unpriced(snapshot: dict[str, Any], account: dict[str, Any]) -> float:
    entered = number(account.get("entered")) or 0.0
    priced = sum(number(order.get("filled")) or 0.0 for order in _exit_fills(account, _entry_side(snapshot)))
    return max(entered - priced, 0.0)


def _session_end(snapshot: dict[str, Any]) -> datetime | None:
    value = number(snapshot.get("session_exit_at_ms"))
    return datetime.fromtimestamp(value / 1000, UTC) if value else None


def reason_for(leg: Leg, snapshot: dict[str, Any], account: dict[str, Any], now: datetime) -> str | None:
    if (number(account.get("entered")) or 0) <= 0 or unpriced(snapshot, account) <= 1e-9:
        return None
    if _held(account) <= 1e-9:
        return "Marked flat without an exit fill: closed outside Volrix, so there's no exit price"
    if account.get("status") == "exit_failed":
        return "The exit was rejected and nothing is closing the position"
    if leg.final:
        return "The leg is closed but this account still holds lots"
    if leg.archived or snapshot.get("archived"):
        return "Left open by an earlier run of the strategy"
    if leg.phase == "attention" or leg.attention:
        return "The leg needs attention: an account holds lots with nothing pending"
    product = str((snapshot.get("execution") or {}).get("product") or "").upper()
    if product in INTRADAY_PRODUCTS:
        if leg.trade_date < ist_date(now):
            return "Intraday position still open after its day"
        end = _session_end(snapshot)
        if end is not None and now > end + SESSION_GRACE:
            return "Intraday position still open after the session's square-off time"
    return None


async def _candidates(db: AsyncSession, now: datetime, manual: list[str]) -> list[Leg]:
    since = ist_date(now) - timedelta(days=RECENT_DAYS)
    return list((await queries.legs_open_recent_or_in(db, since, manual)).scalars())


def _manual_row(row: StrategyTrade | None) -> dict[str, Any] | None:
    if row is None or not row.recon.get("manual"):
        return None
    manual = row.recon["manual"]
    return {
        "trade_id": row.id,
        "exit_price": manual.get("exit_price"),
        "exit_at": manual.get("exit_at"),
        "note": manual.get("note"),
        "at": manual.get("at"),
        "gross_pnl": row.gross_pnl,
        "net_pnl": row.net_pnl,
    }


async def unattended(db: AsyncSession, now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or utcnow()
    trades = {(row.leg_uid, row.account_id): row for row in await queries.trades(db)}
    labels = {row.id: row.label for row in await queries.accounts(db)}
    out = []
    manual_uids = sorted({key[0] for key, row in trades.items() if row.recon.get("manual")})
    for leg in await _candidates(db, now, manual_uids):
        snapshot = leg.snapshot or {}
        for account in snapshot.get("accounts") or []:
            if not isinstance(account, dict):
                continue
            try:
                account_id = int(account.get("account_id"))
            except (TypeError, ValueError):
                continue
            existing = trades.get((leg.uid, account_id))
            manual = _manual_row(existing)
            reason = reason_for(leg, snapshot, account, now)
            if reason is None and manual is None:
                continue
            if reason is None and flat(account):
                continue
            end = _session_end(snapshot)
            lot_size = number(snapshot.get("lot_size")) or 1.0
            held = unpriced(snapshot, account)
            out.append(
                {
                    "leg_uid": leg.uid,
                    "account_id": account_id,
                    "account": labels.get(account_id, f"Account {account_id}"),
                    "strategy_id": int(leg.strategy_id) if str(leg.strategy_id).isdigit() else 0,
                    "strategy_name": snapshot.get("strategy_name") or f"Strategy {leg.strategy_id}",
                    "leg_name": snapshot.get("name"),
                    "display": snapshot.get("display") or snapshot.get("symbol") or leg.instrument,
                    "instrument": leg.instrument,
                    "side": "sell" if str(snapshot.get("side") or "").lower() == "sell" else "buy",
                    "product": (snapshot.get("execution") or {}).get("product"),
                    "currency": currency_of(snapshot),
                    "trade_date": leg.trade_date,
                    "phase": leg.phase,
                    "status": account.get("status"),
                    "entered": number(account.get("entered")) or 0.0,
                    "exited": number(account.get("exited")) or 0.0,
                    "open_lots": held,
                    "lot_size": lot_size,
                    "open_qty": held * lot_size,
                    "entry_avg": number(account.get("entry_avg")),
                    "exit_avg": number(account.get("exit_avg")),
                    "entry_at": snapshot.get("entry_at"),
                    "last_price": number(snapshot.get("ltp")),
                    "suggested_exit_at": (end or now).isoformat(),
                    "reason": reason or "Closed by you",
                    "manual": manual,
                }
            )
    out.sort(key=lambda item: (item["manual"] is not None, str(item["trade_date"])), reverse=False)
    return out


def _manual_account(
    snapshot: dict[str, Any], account: dict[str, Any], side: str, price: float, exit_at: datetime
) -> dict[str, Any]:
    entered = number(account.get("entered")) or 0.0
    fills = _exit_fills(account, _entry_side(snapshot))
    priced = sum(number(order.get("filled")) or 0.0 for order in fills)
    missing = entered - priced
    total = sum((number(order.get("filled")) or 0.0) * (number(order.get("average_price")) or 0.0) for order in fills)
    total += price * missing
    synthetic = {
        "intent_id": None,
        "manual": True,
        "kind": "manual",
        "side": side.upper(),
        "filled": missing,
        "average_price": price,
        "updated_at": exit_at.isoformat(),
    }
    return {
        **account,
        "exited": entered,
        "exit_avg": total / entered,
        "pnl": None,
        "orders": [
            *(order for order in account.get("orders") or [] if not (isinstance(order, dict) and order.get("manual"))),
            synthetic,
        ],
    }


async def close_by_hand(
    db: AsyncSession,
    leg_uid: str,
    account_id: int,
    exit_price: float,
    exit_at: datetime | None,
    note: str | None,
    now: datetime | None = None,
) -> StrategyTrade:
    now = now or utcnow()
    if exit_price <= 0:
        raise UnattendedError("Enter an exit price above zero.")
    leg = await queries.leg_by_uid(db, leg_uid)
    if leg is None:
        raise UnattendedError("That leg doesn't exist any more.")
    snapshot = leg.snapshot or {}
    account = next(
        (
            item
            for item in snapshot.get("accounts") or []
            if isinstance(item, dict) and str(item.get("account_id")) == str(account_id)
        ),
        None,
    )
    if account is None:
        raise UnattendedError("That account isn't on the leg.")
    existing = await queries.trade_of(db, leg_uid, account_id)
    if unpriced(snapshot, account) <= 1e-9 and (existing is None or not existing.recon.get("manual")):
        raise UnattendedError("Every lot in this account already has an exit fill; its trade comes from the leg.")
    if (number(account.get("entered")) or 0) <= 0:
        raise UnattendedError("Nothing was entered in this account.")
    entry_at = datetime.fromisoformat(str(snapshot.get("entry_at")).replace("Z", "+00:00")) if snapshot.get("entry_at") else None
    when = exit_at or now
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    if entry_at is not None and when < entry_at:
        raise UnattendedError("The exit time is before the entry.")
    if when > now + timedelta(minutes=5):
        raise UnattendedError("The exit time is in the future.")
    exit_side = "buy" if str(snapshot.get("side") or "").lower() == "sell" else "sell"
    synthetic = _manual_account(snapshot, account, exit_side, exit_price, when)
    our_orders, child_counts = await order_lookups(db, [synthetic])
    broker_account = await queries.account_by_id(db, account_id)
    planned, reason = plan_trade(leg, snapshot, synthetic, broker_account, our_orders, child_counts)
    if planned is None:
        raise UnattendedError(reason or "Couldn't build the trade.")
    planned["exit_reason"] = "manual_book"
    planned["exit_remark"] = note or "Exit entered by hand"
    planned["recon"] = {
        **planned["recon"],
        "broker": {"state": "unavailable", "text": "The exit was entered by hand, not placed by Volrix"},
        "manual": {
            "exit_price": exit_price,
            "exit_at": when.isoformat(),
            "lots": unpriced(snapshot, account),
            "note": note,
            "reason": reason_for(leg, snapshot, account, now),
            "at": now.isoformat(),
        },
    }
    if existing is None:
        existing = StrategyTrade(**planned, recon_status="manual", built_at=now)
        queries.add_trade(db, existing)
    else:
        for name, value in planned.items():
            setattr(existing, name, value)
        existing.built_at = now
    existing.recon_status = recon_status(existing.recon)
    await db.commit()
    return existing


async def remove_manual(db: AsyncSession, leg_uid: str, account_id: int) -> bool:
    row = await queries.trade_of(db, leg_uid, account_id)
    if row is None or not row.recon.get("manual"):
        return False
    await queries.delete_trade(db, row)
    await db.commit()
    return True
