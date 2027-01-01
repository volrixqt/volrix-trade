from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncSession

from brokers import BROKERS
from core.scheduling.autologin import format_time
from core.scheduling.market_calendar import Calendar
from core.trading import leverage as leverage_rules

from ...database import static_ips as static_ip_queries
from ...database.session import utcnow
from ...models import BrokerAccount, StaticIp
from ...schemas.accounts import AccountOut, ScheduledLoginOut, SessionOut
from ..access.crypto import VaultError
from .account_limits import hit_out
from .accounts_clients import AppSource, redirect_url, vault
from .accounts_schedule import login_calendar, login_schedule
from .accounts_sessions import account_disabled, code_login, login_method, redirect_login
from .network import detect_public_ip
from .static_ips import brief

STATIC_IPS = "volrix.static_ips"


async def _static_ip(db: AsyncSession, static_ip_id: int) -> StaticIp | None:
    known: dict[int, StaticIp] | None = db.info.get(STATIC_IPS)
    if known is None:
        known = {row.id: row for row in await static_ip_queries.all_static_ips(db)}
        db.info[STATIC_IPS] = known
    row = known.get(static_ip_id)
    if row is not None and not inspect(row).expired_attributes and not inspect(row).deleted:
        return row
    row = await static_ip_queries.static_ip_by_id(db, static_ip_id)
    if row is not None:
        known[static_ip_id] = row
    return row


def leverage_settings(account: BrokerAccount) -> dict[str, str]:
    values = (account.settings or {}).get("leverage")
    if not isinstance(values, dict):
        return {}
    return {
        symbol: text
        for symbol in leverage_rules.PERPETUALS
        if (text := leverage_rules.text(leverage_rules.account_value(account.settings, symbol)))
    }


async def account_out(
    request: AppSource, account: BrokerAccount, db: AsyncSession, calendar: Calendar | None = None
) -> AccountOut:
    spec = BROKERS[account.broker].spec
    method = login_method(account)
    credentials_error = None
    try:
        saved = vault(request).decrypt(account.credentials)
    except VaultError as exc:
        saved, credentials_error = {}, str(exc)
    if not account.session:
        session_status = "logged_out"
    elif account.session_expires_at and account.session_expires_at > utcnow():
        session_status = "active"
    else:
        session_status = "expired"
    server_ip = await detect_public_ip() if account.static_ip_id is None else None
    schedule = login_schedule(account)
    next_run = None
    if account.auto_login_enabled:
        now = utcnow()
        next_run = schedule.next_pending(now, calendar or await login_calendar(db, now))
    static_ip = await _static_ip(db, account.static_ip_id) if account.static_ip_id is not None else None
    if static_ip is None and account.static_ip_id is not None:
        server_ip = await detect_public_ip()
    return AccountOut(
        id=account.id,
        broker=account.broker,
        broker_name=spec.name,
        label=account.label,
        static_ip_id=account.static_ip_id,
        static_ip=brief(static_ip) if static_ip is not None else None,
        server_ip=None if static_ip is not None else server_ip,
        login_method=method.id if method else None,
        redirect_login=redirect_login(account),
        code_login=code_login(account),
        auto_login_enabled=account.auto_login_enabled,
        auto_login_time=format_time(schedule.at),
        scheduled_login=ScheduledLoginOut(
            next_run=next_run,
            last_date=account.auto_login_last_date,
            last_at=account.auto_login_last_at,
            last_status=account.auto_login_last_status,
            last_message=account.auto_login_last_message,
        ),
        credentials_set={field.key: bool(saved.get(field.key)) for field in spec.fields},
        credentials_error=credentials_error,
        client_id=account.broker_client_id,
        user_name=account.broker_user_name,
        session=SessionOut(
            status=session_status,
            expires_at=account.session_expires_at,
            last_login_at=account.last_login_at,
        ),
        last_error=account.last_error,
        disabled=account_disabled(account),
        limit_hit=hit_out(account),
        leverage=leverage_settings(account),
        redirect_url=redirect_url(account.broker),
        created_at=account.created_at,
        updated_at=account.updated_at,
    )
