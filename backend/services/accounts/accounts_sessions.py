from datetime import datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from brokers import BROKERS, Session
from brokers.shared.base import LoginMethod
from core.messaging.messaging import ACCOUNTS_UPDATED
from core.scheduling.autologin import ist_date

from ...database import accounts as queries
from ...database.session import ReadSessionLocal, utcnow
from ...models import BrokerAccount
from ..access.crypto import VaultError
from ..instruments.refresh import Access
from ..updates import post_update
from .accounts_clients import AppSource, app_of, broker_client, vault
from .static_ips import account_route

FRESH_SESSION = timedelta(minutes=1)


async def get_account(db: AsyncSession, account_id: int) -> BrokerAccount:
    account = await queries.account_by_id(db, account_id)
    if not account:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This broker account doesn't exist.")
    return account


def stored_session(request: AppSource, account: BrokerAccount) -> Session | None:
    if not account.session or not account.session_expires_at or account.session_expires_at <= utcnow():
        return None
    data = vault(request).decrypt(account.session)
    refresh_until = data.get("refresh_expires_at")
    return Session(
        access_token=data["access_token"],
        expires_at=account.session_expires_at,
        client_id=account.broker_client_id,
        user_name=account.broker_user_name,
        extra=data.get("extra") or {},
        refresh_token=data.get("refresh_token"),
        refresh_expires_at=datetime.fromisoformat(refresh_until) if refresh_until else None,
    )


def session_secret(source: AppSource, session: Session) -> str:
    data: dict = {"access_token": session.access_token, "extra": session.extra}
    if session.refresh_token:
        data["refresh_token"] = session.refresh_token
        if session.refresh_expires_at is not None:
            data["refresh_expires_at"] = session.refresh_expires_at.isoformat()
    return vault(source).encrypt(data)


def require_session(request: AppSource, account: BrokerAccount) -> Session:
    session = stored_session(request, account)
    if not session:
        name = BROKERS[account.broker].spec.name
        raise HTTPException(status.HTTP_409_CONFLICT, f"Log in to {name} first.")
    return session


async def account_changed(source: AppSource, account_id: int) -> None:
    await app_of(source).state.messaging.publish(ACCOUNTS_UPDATED, {"account_id": account_id})


def session_active(account: BrokerAccount, now: datetime | None = None) -> bool:
    return bool(
        account.session and account.session_expires_at and account.session_expires_at > (now or utcnow())
    )


def logged_in_today(account: BrokerAccount, now: datetime | None = None) -> bool:
    now = now or utcnow()
    return (
        session_active(account, now)
        and account.last_login_at is not None
        and ist_date(account.last_login_at) == ist_date(now)
    )


LOGIN_METHOD_SETTING = "login_method"


def login_method(account: BrokerAccount) -> LoginMethod | None:
    return BROKERS[account.broker].spec.login_method((account.settings or {}).get(LOGIN_METHOD_SETTING))


def set_login_method(account: BrokerAccount, method: LoginMethod | None) -> None:
    default = BROKERS[account.broker].spec.login_method()
    other = {k: v for k, v in (account.settings or {}).items() if k != LOGIN_METHOD_SETTING}
    if method is not None and method != default:
        other[LOGIN_METHOD_SETTING] = method.id
    account.settings = other or None


def redirect_login(account: BrokerAccount) -> bool:
    method = login_method(account)
    return method.redirect_login if method else BROKERS[account.broker].spec.redirect_login


def code_login(account: BrokerAccount) -> bool:
    method = login_method(account)
    return bool(method and method.code_login)


DISABLED_SETTING = "disabled"


def account_disabled(account: BrokerAccount) -> bool:
    return bool((account.settings or {}).get(DISABLED_SETTING))


def set_disabled(account: BrokerAccount, disabled: bool) -> None:
    other = {k: v for k, v in (account.settings or {}).items() if k != DISABLED_SETTING}
    account.settings = {**other, DISABLED_SETTING: True} if disabled else other or None


def clear_session(account: BrokerAccount) -> None:
    account.session = None
    account.session_expires_at = None


def open_session(
    source: AppSource, account: BrokerAccount, session: Session, now: datetime | None = None
) -> None:
    now = now or utcnow()
    account.session = session_secret(source, session)
    account.session_expires_at = session.expires_at
    account.broker_client_id = session.client_id or account.broker_client_id
    account.broker_user_name = session.user_name or account.broker_user_name
    account.last_login_at = now
    account.last_error = None
    account.updated_at = now


async def expire_session(source: AppSource, db: AsyncSession, account_id: int, message: str) -> BrokerAccount:
    account = await get_account(db, account_id)
    if account.last_login_at is not None and utcnow() - account.last_login_at < FRESH_SESSION:
        await db.commit()
        return account
    clear_session(account)
    account.last_error = message
    account.updated_at = utcnow()
    await post_update(
        db,
        level="warning",
        category="login",
        title=f"{account.label}: session expired",
        message=message,
        account_id=account_id,
        dedupe_key=f"login:{account_id}:expired",
        cooldown=3600,
    )
    await db.commit()
    await account_changed(source, account_id)
    return account


async def instrument_headers(source: AppSource, sources: list[str]) -> dict[str, Access]:
    wanted = [s for s in sources if s in BROKERS and hasattr(BROKERS[s], "instrument_headers")]
    found: dict[str, Access] = {}
    if not wanted:
        return found
    async with ReadSessionLocal() as db:
        for broker in wanted:
            accounts = list(await queries.accounts_with_session(db, broker, utcnow()))
            for account in accounts:
                try:
                    session = stored_session(source, account)
                    credentials = vault(source).decrypt(account.credentials) if session else None
                    route = await account_route(source, db, account) if credentials else None
                except VaultError:
                    continue
                if session and credentials:
                    headers = broker_client(source, broker).instrument_headers(credentials, session)
                    found[broker] = Access(headers=headers, route=route)
                    break
    return found
