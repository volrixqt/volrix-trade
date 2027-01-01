from __future__ import annotations

import json
from collections import Counter
from datetime import date
from typing import Any

from fastapi import HTTPException, Request

from brokers.delta.rupees import usd_inr

from ...database import performance as queries
from ...database.session import Db, utcnow
from ...database.updates import load_setting
from ...models import BrokerAccount, Setting, StrategyTrade
from ...schemas.performance import Basis, BrokerageIn, BuildIn, CapitalIn, ManualExitIn, Mode, TradeOut
from ..accounts.delta_currency import FUNDS_KEY
from .build import build_trades, flat, last_build, reprice_account
from .charges import BROKERAGE_METHODS, brokerage_plan
from .report import build_report, factor_for
from .unattended import UnattendedError, close_by_hand, remove_manual, unattended

CAPITAL_KEY = "performance_capital"

MONEY_FIELDS = (
    "entry_price",
    "exit_price",
    "entry_reference",
    "exit_reference",
    "gross_pnl",
    "transaction_cost",
    "brokerage",
    "net_pnl",
)
CHARGE_MONEY = frozenset(
    {"referencePrice", "notional", "tradingFee", "gst", "total", "transactionCost", "brokerageFee", "brokerageGst", "brokerage"}
)


def _charges_in(charges: dict[str, Any], factor: float) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in (charges or {}).items():
        if isinstance(value, dict):
            out[key] = _charges_in(value, factor)
        elif key in CHARGE_MONEY and isinstance(value, (int, float)) and not isinstance(value, bool):
            out[key] = value * factor
        else:
            out[key] = value
    return out


def _trade_out(row: StrategyTrade, label: str | None, currency: str, rate: float) -> TradeOut:
    factor = factor_for(row, currency, rate)
    data = {name: getattr(row, name) for name in TradeOut.model_fields if hasattr(row, name)}
    if factor != 1.0:
        for name in MONEY_FIELDS:
            if data.get(name) is not None:
                data[name] = data[name] * factor
        data["charges"] = _charges_in(row.charges, factor)
    data.update(
        currency=currency if factor != 1.0 else row.currency,
        native_currency=row.currency,
        usd_inr=rate if factor != 1.0 else None,
        account=label,
    )
    return TradeOut(**data)


async def delta_display(db: Db) -> str:
    stored = (await load_setting(db, FUNDS_KEY)).get("delta_currency")
    return stored if stored in ("INR", "USD") else "INR"


def _pick_currency(native: set[str], asked: str | None, delta: str) -> tuple[str, list[str]]:
    available = sorted({"INR"} | native) if "USD" in native else sorted(native or {"INR"})
    asked = (asked or "").upper()
    if asked in available:
        return asked, available
    if native == {"USD"} and delta == "USD":
        return "USD", available
    return ("INR" if "INR" in available else available[0]), available


def _shown_currency(rows: list[StrategyTrade], asked: str | None, delta: str) -> tuple[str, list[str]]:
    return _pick_currency({row.currency for row in rows}, asked, delta)


def _in_currency(row: StrategyTrade, currency: str) -> bool:
    return row.currency == currency or (row.currency == "USD" and currency == "INR")


def _scope_key(strategy_id: int | None, account_id: int | None, mode: str, currency: str) -> str:
    return f"{strategy_id or '*'}:{account_id or '*'}:{mode}:{currency}"


async def _capitals(db: Db) -> dict[str, float]:
    row = await queries.setting_by_key(db, CAPITAL_KEY)
    if row is None:
        return {}
    try:
        data = json.loads(row.value)
    except ValueError:
        return {}
    return {str(key): float(value) for key, value in data.items() if isinstance(value, (int, float))}


async def _rows(
    db: Db,
    strategy_id: int | None,
    account_id: int | None,
    mode: str | None,
    start: date | None,
    end: date | None,
) -> list[StrategyTrade]:
    return await queries.trades_matching(db, strategy_id, account_id, mode, start, end)


async def _pending(db: Db) -> int:
    built = {(uid, account) for uid, account in await queries.trade_keys(db)}
    count = 0
    for leg in await queries.final_legs(db):
        for account in (leg.snapshot or {}).get("accounts") or []:
            if not isinstance(account, dict) or not flat(account):
                continue
            try:
                key = (leg.uid, int(account.get("account_id")))
            except (TypeError, ValueError):
                continue
            if key not in built:
                count += 1
    return count


async def scopes(db: Db) -> dict[str, Any]:
    rows = await queries.trade_scopes(db)
    names = {row.id: row.name for row in await queries.strategies(db)}
    accounts = {row.id: row for row in await queries.accounts(db)}
    strategies: dict[int, dict[str, Any]] = {}
    account_out: dict[int, dict[str, Any]] = {}
    for strategy_id, strategy_name, account_id, mode, currency in rows:
        item = strategies.setdefault(
            strategy_id,
            {"id": strategy_id, "name": names.get(strategy_id) or strategy_name, "trades": 0, "modes": set(), "currencies": set(), "accounts": set()},
        )
        item["trades"] += 1
        item["modes"].add(mode)
        item["currencies"].add(currency)
        item["accounts"].add(account_id)
        account = accounts.get(account_id)
        entry = account_out.setdefault(
            account_id,
            {
                "id": account_id,
                "label": account.label if account else f"Account {account_id}",
                "broker": account.broker if account else None,
                "trades": 0,
                "modes": set(),
                "currencies": set(),
            },
        )
        entry["trades"] += 1
        entry["modes"].add(mode)
        entry["currencies"].add(currency)

    def plain(item: dict[str, Any]) -> dict[str, Any]:
        return {key: sorted(value) if isinstance(value, set) else value for key, value in item.items()}

    return {
        "strategies": sorted((plain(item) for item in strategies.values()), key=lambda item: item["name"].lower()),
        "accounts": sorted((plain(item) for item in account_out.values()), key=lambda item: item["label"].lower()),
        "last_build": await last_build(db),
        "pending": await _pending(db),
    }


async def report(
    db: Db,
    strategy_id: int | None = None,
    account_id: int | None = None,
    mode: Mode | None = None,
    currency: str | None = None,
    basis: Basis = "net",
    start: date | None = None,
    end: date | None = None,
    capital: float | None = None,
    exclude: str | None = None,
) -> dict[str, Any]:
    excluded = frozenset(part.strip() for part in (exclude or "").split(",") if part.strip())
    everything = await _rows(db, strategy_id, account_id, None, start, end)
    modes = Counter(row.mode for row in everything)
    chosen_mode = mode or ("live" if modes.get("live") else "paper" if modes.get("paper") else "live")
    in_mode = [row for row in everything if row.mode == chosen_mode]
    chosen_currency, currencies = _shown_currency(in_mode, currency, await delta_display(db))
    rows = [row for row in in_mode if _in_currency(row, chosen_currency)]
    key = _scope_key(strategy_id, account_id, chosen_mode, chosen_currency)
    saved = (await _capitals(db)).get(key)
    used = capital if capital is not None else saved
    rate = float(usd_inr())
    converted = chosen_currency == "INR" and any(row.currency == "USD" for row in rows)
    groups = tuple(
        group
        for group, wanted in (
            ("account", account_id is None),
            ("strategy", strategy_id is None),
            ("pair", account_id is None and strategy_id is None),
        )
        if wanted
    )
    names = {
        "accounts": {row.id: row.label for row in await queries.accounts(db)},
        "strategies": {row.id: row.name for row in await queries.strategies(db)},
    }
    body = build_report(rows, chosen_currency, basis, used, rate, excluded, groups, names)
    return {
        "scope": {"strategy_id": strategy_id, "account_id": account_id, "start": start, "end": end},
        "mode": chosen_mode,
        "modes": sorted(modes),
        "currency": chosen_currency,
        "currencies": currencies,
        "usd_inr": rate if converted else None,
        "basis": basis,
        "capital": used,
        "capital_saved": saved,
        "trades": len(rows),
        "last_build": await last_build(db),
        **body,
    }


async def trades(
    db: Db,
    strategy_id: int | None = None,
    account_id: int | None = None,
    mode: Mode | None = None,
    currency: str | None = None,
    start: date | None = None,
    end: date | None = None,
    limit: int = 2000,
    offset: int = 0,
) -> list[TradeOut]:
    rows = await _rows(db, strategy_id, account_id, mode, start, end)
    shown, _ = _shown_currency(rows, currency, await delta_display(db))
    rows = [row for row in rows if _in_currency(row, shown)]
    labels = {row.id: row.label for row in await queries.accounts(db)}
    rate = float(usd_inr())
    skip = max(0, offset)
    take = max(1, min(limit, 10000))
    page = list(reversed(rows))[skip : skip + take]
    return [_trade_out(row, labels.get(row.account_id), shown, rate) for row in page]


async def trade(trade_id: int, db: Db, currency: str | None = None) -> TradeOut:
    row = await queries.trade_by_id(db, trade_id)
    if row is None:
        raise HTTPException(404, "Trade not found.")
    delta = await delta_display(db)
    native = {row.currency}
    if currency is None and row.currency == "USD" and delta == "USD":
        native |= {c for _, _, _, m, c in await queries.trade_scopes(db) if m == row.mode}
    shown, _ = _pick_currency(native, currency, delta)
    account = await queries.account_by_id(db, row.account_id)
    return _trade_out(row, account.label if account is not None else None, shown, float(usd_inr()))


async def build(body: BuildIn, request: Request, db: Db) -> dict[str, Any]:
    result = await build_trades(db, request.app, rebuild=body.rebuild)
    return {**result.summary(), "skipped_legs": result.skipped[:50]}


async def save_capital(body: CapitalIn, db: Db) -> dict[str, Any]:
    data = await _capitals(db)
    key = _scope_key(body.strategy_id, body.account_id, body.mode, body.currency.upper())
    if body.capital:
        data[key] = float(body.capital)
    else:
        data.pop(key, None)
    value = json.dumps(data)
    row = await queries.setting_by_key(db, CAPITAL_KEY)
    if row is None:
        queries.add_setting(db, Setting(key=CAPITAL_KEY, value=value, updated_at=utcnow()))
    else:
        row.value = value
        row.updated_at = utcnow()
    await db.commit()
    return {"capital": data.get(key)}


async def _account(db: Db, account_id: int) -> BrokerAccount:
    account = await queries.account_by_id(db, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found.")
    return account


async def brokerage_all(db: Db) -> list[dict[str, Any]]:
    return [
        {"account_id": account.id, "label": account.label, "broker": account.broker, **brokerage_plan(account.settings, account.broker)}
        for account in await queries.accounts_by_label(db)
    ]


async def save_brokerage(account_id: int, body: BrokerageIn, db: Db) -> dict[str, Any]:
    account = await _account(db, account_id)
    if body.method not in BROKERAGE_METHODS:
        raise HTTPException(status_code=422, detail="Unknown brokerage method.")
    other = {key: value for key, value in (account.settings or {}).items() if key != "brokerage"}
    account.settings = {**other, "brokerage": body.model_dump()}
    account.updated_at = utcnow()
    await db.commit()
    repriced = await reprice_account(db, account)
    return {"account_id": account.id, **brokerage_plan(account.settings, account.broker), "repriced": repriced}


async def unattended_list(db: Db) -> list[dict[str, Any]]:
    return await unattended(db)


async def unattended_close(leg_uid: str, account_id: int, body: ManualExitIn, db: Db) -> dict[str, Any]:
    try:
        row = await close_by_hand(db, leg_uid, account_id, body.exit_price, body.exit_at, (body.note or "").strip() or None)
    except UnattendedError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {"trade_id": row.id, "gross_pnl": row.gross_pnl, "net_pnl": row.net_pnl, "recon_status": row.recon_status}


async def unattended_reopen(leg_uid: str, account_id: int, db: Db) -> None:
    if not await remove_manual(db, leg_uid, account_id):
        raise HTTPException(status_code=404, detail="There's no exit entered by hand for that leg and account.")
