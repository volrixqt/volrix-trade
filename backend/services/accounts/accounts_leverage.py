import asyncio

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from brokers import BrokerError, SessionExpired
from core.scheduling.market_calendar import DELTA_FO
from core.trading import leverage as leverage_rules

from ...database.session import Db, utcnow
from ...exceptions.errors import FieldErrors
from ...models import BrokerAccount
from ...schemas.accounts import LeverageOut, LeverageProductOut, LeverageUpdate
from ...schemas.envelope import Envelope, ok
from ..updates import post_update
from .accounts_clients import broker_client, vault
from .accounts_out import leverage_settings
from .accounts_sessions import account_changed, expire_session, get_account, require_session
from .static_ips import account_route
from .usage import account_use, describe


def _delta_only(account: BrokerAccount) -> None:
    if account.broker != leverage_rules.BROKER:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Leverage is set on Delta Exchange accounts only.")


async def _leverage_client(request: Request, db: AsyncSession, account: BrokerAccount):
    require_session(request, account)
    credentials = vault(request).decrypt(account.credentials)
    client = broker_client(request, account.broker, await account_route(request, db, account))
    await db.commit()
    return client, credentials


async def _leverage_row(client, credentials: dict[str, str], symbol: str, setting: str | None):
    show = leverage_rules.text
    limits = current = None
    error = None
    try:
        limits = await client.leverage_limits(symbol)
        current = await client.leverage(credentials, limits.product_id)
    except SessionExpired:
        raise
    except BrokerError as exc:
        error = exc.message
    return LeverageProductOut(
        symbol=symbol,
        product_id=limits.product_id if limits else None,
        setting=setting,
        current=show(current.value) if current else None,
        order_margin=show(current.order_margin) if current and current.order_margin is not None else None,
        minimum=show(leverage_rules.MINIMUM),
        maximum=show(limits.maximum) if limits else None,
        high=bool(current and current.value > leverage_rules.HIGH),
        error=error,
    )


async def _leverage_out(request: Request, db: AsyncSession, account: BrokerAccount) -> LeverageOut:
    account_id = account.id
    settings_ = leverage_settings(account)
    client, credentials = await _leverage_client(request, db, account)
    try:
        rows = await asyncio.gather(
            *(
                _leverage_row(client, credentials, symbol, settings_.get(symbol))
                for symbol in leverage_rules.PERPETUALS
            )
        )
    except SessionExpired as exc:
        await expire_session(request, db, account_id, exc.message)
        raise HTTPException(status.HTTP_409_CONFLICT, exc.message) from None
    return LeverageOut(
        account_id=account_id, high_above=leverage_rules.text(leverage_rules.HIGH), products=list(rows)
    )


async def read_leverage(account_id: int, request: Request, db: Db) -> Envelope[LeverageOut]:
    account = await get_account(db, account_id)
    _delta_only(account)
    return ok(await _leverage_out(request, db, account))


async def update_leverage(
    account_id: int, body: LeverageUpdate, request: Request, db: Db
) -> Envelope[LeverageOut]:
    account = await get_account(db, account_id)
    _delta_only(account)
    wanted: dict[str, object] = {}
    errors: dict[str, str] = {}
    for symbol, raw in body.leverage.items():
        key = f"leverage.{symbol}"
        if symbol not in leverage_rules.PERPETUALS:
            errors[key] = f"Leverage is set for {' and '.join(leverage_rules.PERPETUALS)} only."
            continue
        try:
            wanted[symbol] = leverage_rules.parse(raw)
        except leverage_rules.LeverageInvalid as exc:
            errors[key] = exc.message
    if errors:
        raise FieldErrors(errors)
    client, credentials = await _leverage_client(request, db, account)
    saved = dict(leverage_settings(account))
    show = leverage_rules.text
    changed: dict[str, int] = {}
    try:
        for symbol, value in wanted.items():
            key = f"leverage.{symbol}"
            if value is None:
                saved.pop(symbol, None)
                continue
            limits = await client.leverage_limits(symbol)
            if limits.maximum is not None and value > limits.maximum:
                errors[key] = (
                    f"Delta allows {show(leverage_rules.MINIMUM)}x to {show(limits.maximum)}x on {symbol}."
                )
                break
            try:
                result = await client.set_leverage(credentials, limits.product_id, value)
            except SessionExpired:
                raise
            except BrokerError as exc:
                errors[key] = f"Delta didn't change {symbol}'s leverage: {exc.message}"
                break
            if result.value != value:
                errors[key] = f"Delta answered {show(result.value)}x for {symbol}, not {show(value)}x."
                break
            saved[symbol] = show(value)
            changed[symbol] = limits.product_id
    except SessionExpired as exc:
        await expire_session(request, db, account_id, exc.message)
        raise HTTPException(status.HTTP_409_CONFLICT, exc.message) from None
    except BrokerError as exc:
        errors.setdefault("leverage", exc.message)
    account = await get_account(db, account_id)
    other = {k: v for k, v in (account.settings or {}).items() if k != "leverage"}
    account.settings = {**other, "leverage": saved} if saved else other or None
    account.updated_at = utcnow()
    warning = await _leverage_warning(db, account, changed, saved)
    await db.commit()
    await account_changed(request, account_id)
    if errors:
        raise FieldErrors(errors)
    out = await _leverage_out(request, db, account)
    out.warning = warning
    return ok(out)


async def _leverage_warning(
    db: AsyncSession, account: BrokerAccount, changed: dict[str, int], saved: dict[str, str]
) -> str | None:
    if not changed:
        return None
    use = await account_use(db, account)
    parts = []
    for symbol, product_id in changed.items():
        held = use.on(symbol, f"{DELTA_FO}:{product_id}")
        if held.legs or held.orders:
            parts.append(
                f"{describe(held)} Delta re-margins open orders on {symbol} at once with the new "
                f"{saved[symbol]}x leverage."
            )
    if not parts:
        return None
    warning = " ".join(parts)
    await post_update(
        db,
        level="info",
        category="login",
        title=f"{account.label}: leverage changed with open positions",
        message=warning,
        account_id=account.id,
    )
    return warning
