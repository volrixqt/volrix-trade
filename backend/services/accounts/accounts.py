from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from brokers import BROKERS
from brokers.shared.base import BrokerSpec, LoginMethod
from brokers.shared.capabilities import OI_NO, OI_UNVERIFIED, OI_YES, STREAMS
from core.scheduling.autologin import format_time, parse_login_time

from ...database import accounts as queries
from ...database import static_ips as static_ip_queries
from ...database.session import Db, utcnow
from ...exceptions.errors import Conflict, FieldErrors
from ...models import BrokerAccount
from ...schemas.accounts import (
    AccountCreate,
    AccountOut,
    AccountUpdate,
    BrokerFieldOut,
    BrokerOut,
    BrokerStreamOut,
    LoginMethodOut,
)
from ..access.crypto import VaultError
from ..updates import post_update
from .accounts_clients import broker_client, redirect_url, vault
from .accounts_credentials import _ensure_not_duplicate, _merge_credentials
from .accounts_out import account_out
from .accounts_paper import PAPER_BROKER, PAPER_KEPT, is_paper_account
from .accounts_schedule import login_calendar
from .accounts_sessions import (
    account_changed,
    account_disabled,
    clear_session,
    get_account,
    login_method,
    open_session,
    set_disabled,
    set_login_method,
)
from .usage import FORCED, account_use, change_warning, delete_refusal, disable_refusal


def _stream_out(broker: str) -> BrokerStreamOut | None:
    limits = STREAMS.get(broker)
    if limits is None:
        return None
    return BrokerStreamOut(
        connections=limits.connections,
        per_connection=limits.per_connection,
        total=limits.total,
        unit=limits.unit,
        verified=limits.verified,
        recommended=limits.recommended,
        caution=limits.caution,
        oi=_oi_summary(limits.oi),
        mcx="MCX_FO" in limits.oi,
    )


def _oi_summary(oi: dict[str, str]) -> str:
    states = set(oi.values())
    if OI_NO in states:
        return OI_NO
    if OI_UNVERIFIED in states:
        return OI_UNVERIFIED
    return OI_YES


async def list_brokers() -> list[BrokerOut]:
    return [
        BrokerOut(
            id=spec.id,
            name=spec.name,
            fields=[BrokerFieldOut(**field.__dict__) for field in spec.fields],
            console_url=spec.console_url,
            console_help=spec.console_help,
            redirect_help=spec.redirect_help,
            redirect_url=redirect_url(spec.id),
            redirect_login=spec.redirect_login,
            test_orders=spec.test_orders,
            auto_login_help=spec.auto_login_help,
            default_test_symbol=spec.default_test_symbol,
            simulated=spec.simulated,
            stream=_stream_out(spec.id),
            login_methods=[
                LoginMethodOut.model_validate(method, from_attributes=True) for method in spec.login_methods
            ],
        )
        for spec in (broker.spec for broker in BROKERS.values())
    ]


async def _ensure_static_ip(db: AsyncSession, spec: BrokerSpec, static_ip_id: int | None) -> None:
    if static_ip_id is None:
        return
    if spec.simulated:
        raise FieldErrors({"static_ip_id": f"{spec.name} never calls a broker, so it can't use a static IP."})
    if await static_ip_queries.static_ip_by_id(db, static_ip_id) is None:
        raise FieldErrors({"static_ip_id": "This static IP doesn't exist. Choose another one."})


async def _ensure_unique_label(db: AsyncSession, label: str, account_id: int | None = None) -> None:
    existing = await queries.account_id_by_label(db, label)
    if existing is not None and existing != account_id:
        raise FieldErrors({"label": "You already have an account with this name."})


def _chosen_method(spec: BrokerSpec, method_id: str | None) -> LoginMethod | None:
    if method_id is not None and method_id not in {method.id for method in spec.login_methods}:
        raise FieldErrors({"login_method": f"{spec.name} doesn't have this login method."})
    return spec.login_method(method_id)


async def list_accounts(request: Request, db: Db) -> list[AccountOut]:
    accounts = (await queries.accounts_by_creation(db)).all()
    calendar = await login_calendar(db)
    return [await account_out(request, account, db, calendar) for account in accounts]


async def create_account(body: AccountCreate, request: Request, db: Db) -> AccountOut:
    spec = BROKERS[body.broker].spec
    if body.broker == PAPER_BROKER and await queries.first_account_id_of(db, PAPER_BROKER):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "There is already a Paper account; every paper trade runs on it."
        )
    method = _chosen_method(spec, body.login_method)
    credentials, _ = _merge_credentials(spec, {}, body.credentials, body.auto_login_enabled, method)
    await _ensure_unique_label(db, body.label)
    await _ensure_not_duplicate(request, db, body.broker, credentials)
    await _ensure_static_ip(db, spec, body.static_ip_id)
    now = utcnow()
    account = BrokerAccount(
        broker=body.broker,
        label=body.label,
        static_ip_id=body.static_ip_id,
        auto_login_enabled=body.auto_login_enabled,
        auto_login_time=body.auto_login_time or format_time(parse_login_time(None)),
        credentials=vault(request).encrypt(credentials),
        created_at=now,
        updated_at=now,
    )
    set_login_method(account, method)
    if spec.simulated:
        open_session(request, account, await broker_client(request, body.broker).auto_login(credentials), now)
    queries.add_account(db, account)
    await db.commit()
    await account_changed(request, account.id)
    return await account_out(request, account, db)


async def read_account(account_id: int, request: Request, db: Db) -> AccountOut:
    return await account_out(request, await get_account(db, account_id), db)


async def update_account(account_id: int, body: AccountUpdate, request: Request, db: Db) -> AccountOut:
    account = await get_account(db, account_id)
    spec = BROKERS[account.broker].spec
    auto_login = account.auto_login_enabled if body.auto_login_enabled is None else body.auto_login_enabled
    try:
        saved = vault(request).decrypt(account.credentials)
    except VaultError:
        saved = {}
    method = login_method(account) if body.login_method is None else _chosen_method(spec, body.login_method)
    credentials, app_changed = _merge_credentials(spec, saved, body.credentials, auto_login, method)
    await _ensure_not_duplicate(request, db, account.broker, credentials, account.id)
    changes = []
    if app_changed and account.session:
        changes.append("app")
    ip_changed = "static_ip_id" in body.model_fields_set and body.static_ip_id != account.static_ip_id
    login_changed = credentials != saved or method != login_method(account) or ip_changed
    if ip_changed:
        await _ensure_static_ip(db, spec, body.static_ip_id)
        changes.append("static_ip")
    if changes:
        await _guard_change(db, account, changes, body.force)
    if body.label is not None:
        await _ensure_unique_label(db, body.label, account.id)
        account.label = body.label
    if "static_ip_id" in body.model_fields_set:
        await _ensure_static_ip(db, spec, body.static_ip_id)
        account.static_ip_id = body.static_ip_id
    account.auto_login_enabled = auto_login
    if method != login_method(account):
        set_login_method(account, method)
        await queries.delete_login_states_of(db, account.id)
    if body.auto_login_time is not None:
        account.auto_login_time = body.auto_login_time
    account.credentials = vault(request).encrypt(credentials)
    if app_changed:
        clear_session(account)
    logged_in = bool(account.session and account.session_expires_at and account.session_expires_at > utcnow())
    if login_changed and not logged_in:
        account.last_error = None
    account.updated_at = utcnow()
    await db.commit()
    await account_changed(request, account.id)
    return await account_out(request, account, db)


async def delete_account(account_id: int, request: Request, db: Db) -> None:
    account = await get_account(db, account_id)
    if is_paper_account(account) and await queries.count_accounts_of(db, PAPER_BROKER) == 1:
        raise HTTPException(status.HTTP_409_CONFLICT, PAPER_KEPT.format(what="deleted"))
    use = await account_use(db, account)
    refusal = delete_refusal(use)
    if refusal:
        raise Conflict(refusal, in_use=use.to_dict())
    await queries.remove_account(db, account)
    await queries.delete_setting(db, last_funds_key(account_id))
    await db.commit()
    await account_changed(request, account_id)


def last_funds_key(account_id: int) -> str:
    return f"funds_last:{account_id}"


async def _guard_change(db: AsyncSession, account: BrokerAccount, changes: list[str], force: bool) -> None:
    use = await account_use(db, account)
    if not use.in_use:
        return
    message = change_warning(use, changes)
    if not force:
        raise Conflict(message, force=True, in_use=use.to_dict())
    await post_update(
        db,
        level="warning",
        category="login",
        title=f"{account.label}: {' and '.join(FORCED[change] for change in changes)} while in use",
        message=message,
        account_id=account.id,
    )


async def disable_account(account_id: int, request: Request, db: Db) -> AccountOut:
    account = await get_account(db, account_id)
    if is_paper_account(account):
        raise HTTPException(status.HTTP_409_CONFLICT, PAPER_KEPT.format(what="disabled"))
    if account_disabled(account):
        return await account_out(request, account, db)
    use = await account_use(db, account)
    refusal = disable_refusal(use)
    if refusal:
        raise Conflict(refusal, in_use=use.to_dict())
    set_disabled(account, True)
    account.updated_at = utcnow()
    await post_update(
        db,
        level="info",
        category="login",
        title=f"{account.label}: disabled",
        message="Orders are off for this account until you enable it again. It stays logged in.",
        account_id=account_id,
    )
    await db.commit()
    await account_changed(request, account_id)
    return await account_out(request, account, db)


async def enable_account(account_id: int, request: Request, db: Db) -> AccountOut:
    account = await get_account(db, account_id)
    if not account_disabled(account):
        return await account_out(request, account, db)
    set_disabled(account, False)
    account.updated_at = utcnow()
    await db.commit()
    await account_changed(request, account_id)
    return await account_out(request, account, db)
