from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from brokers import BROKERS
from brokers.network.route import TOKEN_TYPES, Route, proxy_url
from brokers.shared.base import RouteError
from core.messaging.messaging import ACCOUNTS_UPDATED

from ...database import static_ips as queries
from ...database.session import Db, SessionLocal, utcnow
from ...exceptions.errors import FieldErrors, broker_error_response
from ...models import BrokerAccount, StaticIp
from ...schemas.addresses import INSIDE
from ...schemas.static_ips import StaticIpBrief, StaticIpCreate, StaticIpOut, StaticIpUpdate, StaticIpUser
from ..access.crypto import Vault
from ..updates import post_update
from .network import IpProbe, inside_address, probe_public_ip

log = logging.getLogger("volrix.static_ips")

FAILING_COOLDOWN = 6 * 3600

AppSource = Request | FastAPI


def _app(source: AppSource) -> FastAPI:
    return source.app if isinstance(source, Request) else source


def _vault(source: AppSource) -> Vault:
    return _app(source).state.vault


def failing_key(static_ip_id: int) -> str:
    return f"static-ip:{static_ip_id}:failing"


def route_of(vault: Vault, row: StaticIp) -> Route:
    password = vault.decrypt(row.password).get("password") if row.password else None
    token = vault.decrypt(row.token).get("token") if row.token else None
    return Route(row.id, row.label, proxy_url(row.type, row.host, row.port, row.username, password), token)


async def account_route(source: AppSource, db: AsyncSession, account: BrokerAccount) -> Route | None:
    if account.static_ip_id is None:
        return None
    row = await queries.static_ip_by_id(db, account.static_ip_id)
    return route_of(_vault(source), row) if row is not None else None


def brief(row: StaticIp) -> StaticIpBrief:
    return StaticIpBrief(
        id=row.id,
        label=row.label,
        type=row.type,
        host=row.host,
        port=row.port,
        exit_ip=row.exit_ip,
        last_checked_at=row.last_checked_at,
        last_latency_ms=row.last_latency_ms,
        last_error=row.last_error,
    )


def static_ip_out(row: StaticIp, users: list[BrokerAccount]) -> StaticIpOut:
    return StaticIpOut(
        **brief(row).model_dump(),
        username=row.username,
        password_set=bool(row.password),
        token_set=bool(row.token),
        accounts=[
            StaticIpUser(
                id=account.id,
                label=account.label,
                broker=account.broker,
                broker_name=BROKERS[account.broker].spec.name,
            )
            for account in users
        ],
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def users_of(db: AsyncSession, static_ip_id: int) -> list[BrokerAccount]:
    return list(await queries.accounts_on(db, static_ip_id))


async def get_static_ip(db: AsyncSession, static_ip_id: int) -> StaticIp:
    row = await queries.static_ip_by_id(db, static_ip_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This static IP doesn't exist.")
    return row


async def _ensure_unique_label(db: AsyncSession, label: str, static_ip_id: int | None = None) -> None:
    existing = await queries.static_ip_id_by_label(db, label)
    if existing is not None and existing != static_ip_id:
        raise FieldErrors({"label": "You already have a static IP with this name."})


def _ensure_one_login(body: StaticIpCreate | StaticIpUpdate) -> None:
    if body.token and (body.username or body.password):
        raise FieldErrors({"token": "Use either an access token or a user ID and password, not both."})


def _ensure_token_type(kind: str) -> None:
    if kind not in TOKEN_TYPES:
        raise FieldErrors({"token": "SOCKS5 proxies can't take an access token. Choose HTTP or HTTPS."})


def _names(accounts: list[BrokerAccount]) -> str:
    names = [f"“{account.label}”" for account in accounts]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


async def _publish(source: AppSource, account_ids: list[int]) -> None:
    for account_id in account_ids:
        await _app(source).state.messaging.publish(ACCOUNTS_UPDATED, {"account_id": account_id})


async def record_failure(
    db: AsyncSession, row: StaticIp, message: str, account_id: int | None = None
) -> None:
    row.last_error = message
    users = await users_of(db, row.id)
    if not users:
        return
    await post_update(
        db,
        level="error",
        category="network",
        title=f"Static IP “{row.label}” isn't working",
        message=(
            f"{message} Broker calls for {_names(users)} go only through this static IP, so logins fail "
            "and orders are rejected until it works again. Check it on the Brokers page."
        ),
        account_id=account_id or (users[0].id if len(users) == 1 else None),
        dedupe_key=failing_key(row.id),
        cooldown=FAILING_COOLDOWN,
    )


async def record_success(db: AsyncSession, row: StaticIp) -> None:
    if row.last_error is None:
        return
    row.last_error = None
    await queries.release_dedupe_key(db, failing_key(row.id))


async def note_route_failure(route_id: int | None, message: str, account_id: int | None = None) -> None:
    if route_id is None:
        return
    try:
        async with SessionLocal() as db:
            row = await queries.static_ip_by_id(db, route_id)
            if row is not None:
                await record_failure(db, row, message, account_id)
            await db.commit()
    except Exception:
        log.exception("Couldn't record a failure of static IP %s", route_id)


async def note_route_success(route_id: int | None) -> None:
    if route_id is None:
        return
    async with SessionLocal() as db:
        row = await queries.static_ip_by_id(db, route_id)
        if row is not None and row.last_error is not None:
            await record_success(db, row)
        await db.commit()


async def run_check(source: AppSource, db: AsyncSession, static_ip_id: int) -> StaticIp:
    row = await get_static_ip(db, static_ip_id)
    route = route_of(_vault(source), row)
    host = row.host
    await db.commit()
    inside = await inside_address(host)
    if inside is None:
        probe = await probe_public_ip(route)
    else:
        probe = IpProbe(None, None, route.failure(f"{host} points at {inside}, {INSIDE}, so it wasn't tried"))
    row = await get_static_ip(db, static_ip_id)
    row.last_checked_at = utcnow()
    if probe.ip:
        row.exit_ip = probe.ip
        row.last_latency_ms = probe.latency_ms
        await record_success(db, row)
        log.info("Static IP %s (%s) exits at %s", row.label, route.masked, probe.ip)
    else:
        row.last_latency_ms = None
        await record_failure(db, row, probe.error or route.failure("the check failed"))
        log.warning("Static IP %s (%s) check failed: %s", row.label, route.masked, probe.error)
    await db.commit()
    return row


async def list_static_ips(db: Db) -> list[StaticIpOut]:
    rows = list(await queries.all_static_ips(db))
    return [static_ip_out(row, await users_of(db, row.id)) for row in rows]


async def create_static_ip(body: StaticIpCreate, request: Request, db: Db) -> StaticIpOut:
    _ensure_one_login(body)
    if body.token:
        _ensure_token_type(body.type)
    if body.password and not body.username:
        raise FieldErrors({"username": "Enter the user ID that goes with this password."})
    await _ensure_unique_label(db, body.label)
    now = utcnow()
    row = StaticIp(
        label=body.label,
        type=body.type,
        host=body.host,
        port=int(body.port),
        username=body.username,
        password=_vault(request).encrypt({"password": body.password}) if body.password else None,
        token=_vault(request).encrypt({"token": body.token}) if body.token else None,
        created_at=now,
        updated_at=now,
    )
    queries.add_static_ip(db, row)
    await db.commit()
    row = await run_check(request, db, row.id)
    return static_ip_out(row, [])


async def read_static_ip(static_ip_id: int, db: Db) -> StaticIpOut:
    row = await get_static_ip(db, static_ip_id)
    return static_ip_out(row, await users_of(db, static_ip_id))


async def update_static_ip(static_ip_id: int, body: StaticIpUpdate, request: Request, db: Db) -> StaticIpOut:
    _ensure_one_login(body)
    row = await get_static_ip(db, static_ip_id)
    before = (row.type, row.host, row.port, row.username, row.password, row.token)
    if body.label is not None:
        await _ensure_unique_label(db, body.label, static_ip_id)
        row.label = body.label
    if body.type is not None:
        row.type = body.type
    if body.host is not None:
        row.host = body.host
    if body.port is not None:
        row.port = int(body.port)
    if body.username is not None:
        row.username = body.username or None
        if row.username:
            row.token = None
        else:
            row.password = None
    if body.password:
        if not row.username:
            raise FieldErrors({"username": "Enter the user ID that goes with this password."})
        row.password = _vault(request).encrypt({"password": body.password})
    if body.token:
        row.token = _vault(request).encrypt({"token": body.token})
        row.username = row.password = None
    elif body.token is not None:
        row.token = None
    if row.token:
        _ensure_token_type(row.type)
    row.updated_at = utcnow()
    changed = before != (row.type, row.host, row.port, row.username, row.password, row.token)
    await db.commit()
    if changed:
        row = await run_check(request, db, static_ip_id)
    users = await users_of(db, static_ip_id)
    await db.commit()
    await _publish(request, [account.id for account in users])
    return static_ip_out(row, users)


async def check_static_ip(static_ip_id: int, request: Request, db: Db) -> StaticIpOut:
    row = await run_check(request, db, static_ip_id)
    users = await users_of(db, static_ip_id)
    await db.commit()
    await _publish(request, [account.id for account in users])
    return static_ip_out(row, users)


async def delete_static_ip(static_ip_id: int, db: Db) -> None:
    row = await get_static_ip(db, static_ip_id)
    users = await users_of(db, static_ip_id)
    if users:
        verb = "uses" if len(users) == 1 else "use"
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{_names(users)} {verb} “{row.label}”. Move {'it' if len(users) == 1 else 'them'} to another "
            "static IP or to this server's IP first.",
        )
    await queries.remove_static_ip(db, row)
    await db.commit()


def install(app: FastAPI) -> None:
    @app.exception_handler(RouteError)
    async def route_error(_request: Request, exc: RouteError) -> JSONResponse:
        await note_route_failure(exc.route_id, exc.message)
        return broker_error_response(exc)
