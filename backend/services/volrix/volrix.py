from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from ...config.settings import settings
from ...database import volrix as queries
from ...database.session import Db, utcnow
from ...exceptions.errors import FieldErrors
from ...models import Setting, VolrixAccount, VolrixImport
from ...schemas.volrix import (
    AccountOut,
    CallbackIn,
    CallbackOut,
    ChatActionOut,
    ChatActionsOut,
    ChatIn,
    ChatOut,
    ConnectIn,
    DraftOut,
    DraftsOut,
    FileIn,
    ImportedOut,
    LinkIn,
)
from ..strategies.code_check import check
from ..strategies.spec import MAX_DESCRIPTION, ParamsIn, StrategyIn
from ..strategies.strategies import add_strategy
from ..updates import post_update
from . import session
from .client import VolrixClient, VolrixError, pkce_pair
from .drafts import (
    HIDDEN,
    DraftError,
    draft,
    free_name,
    given_params,
    read_file,
    shared_token,
)
from .relay import ChatRelay, relay_of
from .session import RECONNECT

PENDING_PREFIX = "volrix.pending."
PENDING_TTL = timedelta(minutes=20)
CALLBACK_PATH = "/volrix/callback"
MAX_REDIRECTS = 5


def account_out(row: VolrixAccount, relay: ChatRelay) -> AccountOut:
    return AccountOut(
        id=row.id,
        sub=row.sub,
        email=row.email,
        name=row.name,
        connected_at=row.connected_at,
        last_used_at=row.last_used_at,
        needs_reconnect=row.last_error is not None,
        last_error=row.last_error,
        chat=ChatOut(**relay.view(row)),
    )


def _client(request: Request) -> VolrixClient:
    return session.client(request.app)


def _tokens(request: Request) -> dict[int, tuple[str, float]]:
    return session.tokens(request.app)


def _unavailable(exc: VolrixError) -> HTTPException:
    return HTTPException(status.HTTP_502_BAD_GATEWAY, exc.message)


def _no_connections(exc: VolrixError) -> HTTPException:
    if exc.status != 404:
        return _unavailable(exc)
    return HTTPException(
        status.HTTP_502_BAD_GATEWAY,
        f"{settings.volrix_api_url} doesn't accept account connections yet.",
    )


async def _registration(request: Request, db: AsyncSession) -> dict[str, Any] | None:
    return await session.registration(request.app, db)


async def _save_registration(request: Request, db: AsyncSession, registration: dict[str, Any]) -> None:
    await session.save_registration(request.app, db, registration)


async def _register(request: Request, db: AsyncSession, redirect_uri: str) -> dict[str, Any]:
    client = _client(request)
    host = urlsplit(redirect_uri).netloc
    name = f"Volrix Trade at {host}"
    reply = await client.register(name, [redirect_uri], str(getattr(request.app, "version", "")))
    registration = {"instance_name": name, **reply, "base": client.base}
    await _save_registration(request, db, registration)
    return registration


async def _registered_for(request: Request, db: AsyncSession, redirect_uri: str) -> dict[str, Any]:
    registration = await _registration(request, db)
    if registration is None:
        return await _register(request, db, redirect_uri)
    uris = list(registration.get("redirect_uris") or [])
    if redirect_uri in uris:
        return registration
    wanted = [redirect_uri, *[u for u in uris if u != redirect_uri]][:MAX_REDIRECTS]
    try:
        reply = await _client(request).update_instance(registration, redirect_uris=wanted)
    except VolrixError as exc:
        if exc.unregistered:
            return await _register(request, db, redirect_uri)
        raise
    registration = {**registration, **reply}
    await _save_registration(request, db, registration)
    return registration


def _clean_origin(origin: str) -> str:
    parts = urlsplit(origin.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.path not in ("", "/"):
        raise FieldErrors({"origin": "Open Volrix Trade from its usual address and try again."})
    return f"{parts.scheme}://{parts.netloc}"


def _clean_return(path: str) -> str:
    if not path.startswith("/") or path[1:2] in ("/", "\\") or "\\" in path:
        return "/"
    if any(ord(char) < 32 or ord(char) == 127 for char in path):
        return "/"
    parts = urlsplit(path)
    return "/" if parts.scheme or parts.netloc else path


async def _drop_old_pending(request: Request, db: AsyncSession) -> None:
    cutoff = utcnow() - PENDING_TTL
    for row in await queries.settings_with_prefix(db, PENDING_PREFIX):
        if row.updated_at < cutoff:
            await queries.delete_setting(db, row)


async def list_accounts(request: Request, db: Db) -> list[AccountOut]:
    rows = await queries.accounts(db)
    relay = relay_of(request.app)
    return [account_out(row, relay) for row in rows]


async def connect(body: ConnectIn, request: Request, db: Db) -> dict[str, str]:
    redirect_uri = _clean_origin(body.origin) + CALLBACK_PATH
    try:
        registration = await _registered_for(request, db, redirect_uri)
    except VolrixError as exc:
        raise _no_connections(exc) from None
    await _drop_old_pending(request, db)
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(24)
    pending = {"verifier": verifier, "redirect_uri": redirect_uri, "return_to": _clean_return(body.return_to)}
    queries.add_setting(
        db,
        Setting(
            key=PENDING_PREFIX + state, value=request.app.state.vault.encrypt(pending), updated_at=utcnow()
        ),
    )
    await db.commit()
    return {"url": _client(request).authorize_url(registration, redirect_uri, challenge, state)}


async def callback(body: CallbackIn, request: Request, db: Db) -> CallbackOut:
    row = await queries.setting_by_key(db, PENDING_PREFIX + body.state)
    if row is None or row.updated_at < utcnow() - PENDING_TTL:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This Volrix link has expired. Connect again.")
    pending = request.app.state.vault.decrypt(row.value)
    await queries.delete_setting(db, row)
    await db.commit()
    if body.error or not body.code:
        message = (
            "You didn't allow access on Volrix."
            if body.error == "access_denied"
            else (f"Volrix didn't connect: {body.error or 'no code came back'}.")
        )
        raise HTTPException(status.HTTP_400_BAD_REQUEST, message)
    registration = await _registration(request, db)
    if registration is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This Volrix link has expired. Connect again.")
    try:
        tokens = await _client(request).exchange(
            registration, body.code, pending["redirect_uri"], pending["verifier"]
        )
    except VolrixError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.message) from None
    identity = tokens.get("account") or {}
    sub = str(identity.get("sub") or "")
    if not sub or not tokens.get("refresh_token"):
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Volrix didn't say which account was connected.")
    now = utcnow()
    account = await queries.account_by_sub(db, sub)
    if account is None:
        account = VolrixAccount(sub=sub, connected_at=now)
        queries.add_account(db, account)
    account.email = str(identity.get("email") or "")[:320]
    account.name = str(identity.get("name") or "")[:200]
    account.connected_at = now
    account.last_error = None
    account.chat_stop = account.chat_note = None
    session.store_tokens(request.app, account, tokens, now)
    await db.commit()
    session.cache(request.app, account.id, tokens)
    relay = relay_of(request.app)
    await relay.apply(account)
    return CallbackOut(account=account_out(account, relay), return_to=pending["return_to"])


async def _account(db: AsyncSession, account_id: int) -> VolrixAccount:
    account = await queries.account_by_id(db, account_id)
    if account is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such Volrix account.")
    return account


async def _access(request: Request, db: AsyncSession, account: VolrixAccount, fresh: bool = False) -> str:
    try:
        return await session.access_token(request.app, db, account.id, fresh)
    except session.NeedsReconnect:
        raise HTTPException(status.HTTP_409_CONFLICT, RECONNECT) from None
    except VolrixError as exc:
        raise _unavailable(exc) from None


async def _with_access(request: Request, db: AsyncSession, account: VolrixAccount, call):
    access = await _access(request, db, account)
    try:
        result = await call(access)
    except VolrixError as exc:
        if exc.status != status.HTTP_401_UNAUTHORIZED:
            if exc.status == status.HTTP_404_NOT_FOUND:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND, "That strategy isn't in this Volrix account."
                ) from None
            if exc.reconnect:
                await db.commit()
                account.last_error = RECONNECT
                await db.commit()
                raise HTTPException(status.HTTP_409_CONFLICT, exc.message) from None
            raise _unavailable(exc) from None
        access = await _access(request, db, account, fresh=True)
        try:
            result = await call(access)
        except VolrixError as again:
            raise _unavailable(again) from None
    await db.commit()
    account.last_used_at = utcnow()
    await db.commit()
    return result


async def disconnect(account_id: int, request: Request, db: Db) -> None:
    await relay_of(request.app).stop(account_id)
    account = await _account(db, account_id)
    registration = await _registration(request, db)
    refresh_token = request.app.state.vault.decrypt(account.credentials).get("refresh_token", "")
    await db.commit()
    if registration is not None:
        try:
            await _client(request).revoke(registration, refresh_token)
        except VolrixError:
            pass
    _tokens(request).pop(account_id, None)
    row = await queries.account_by_id(db, account_id)
    if row is not None:
        await queries.delete_account(db, row)
        await db.commit()


CHAT_UPDATES = {
    "read": ("info", "Volrix chat can read this instance", "Volrix chat can look at {who}'s view here, not change it."),
    "act": (
        "warning",
        "Volrix chat can act on this instance",
        "Through {who}, Volrix chat can use every tool here: place, change or cancel real orders, stop or delete "
        "strategies, and change or delete broker accounts, credentials and history. Each action asks for "
        "approval in Volrix chat first. Turn it off in Settings → Volrix accounts.",
    ),
    "off": ("info", "Volrix chat access turned off", "Volrix chat can no longer reach this instance through {who}."),
}


async def set_chat_mode(account_id: int, body: ChatIn, request: Request, db: Db) -> AccountOut:
    account = await _account(db, account_id)
    changed = account.chat_mode != body.mode
    account.chat_mode = body.mode
    account.chat_stop = account.chat_note = None
    if changed:
        level, title, message = CHAT_UPDATES[body.mode]
        who = account.email or account.name or "a Volrix account"
        await post_update(db, level=level, category="security", title=title, message=message.format(who=who))
    await db.commit()
    relay = relay_of(request.app)
    await relay.apply(account)
    return account_out(account, relay)


async def list_chat_actions(
    request: Request,
    db: Db,
    account_id: int | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> ChatActionsOut:
    total = await queries.count_chat_actions(db, account_id) or 0
    rows = (await queries.chat_actions(db, account_id, limit, offset)).all()
    items = [ChatActionOut.model_validate(row, from_attributes=True) for row in rows]
    other = relay_of(request.app).counted(account_id)
    return ChatActionsOut(items=items, total=total, limit=limit, offset=offset, other_calls=other)


async def _imported(db: AsyncSession, volrix_ids: list[str]) -> dict[str, ImportedOut]:
    if not volrix_ids:
        return {}
    rows = await queries.imports_of(db, volrix_ids)
    return {
        volrix_id: ImportedOut(strategy_id=strategy_id, name=name, revision=revision)
        for volrix_id, revision, strategy_id, name in rows
    }


async def list_strategies(
    account_id: int,
    request: Request,
    db: Db,
    search: str = Query("", max_length=100),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    account = await _account(db, account_id)
    client = _client(request)
    registration = await _registration(request, db) or {}
    data = await _with_access(
        request,
        db,
        account,
        lambda access: client.strategies(registration, access, search.strip(), limit, offset),
    )
    items = [item for item in (data or {}).get("items", []) if isinstance(item, dict)]
    imported = await _imported(db, [str(item.get("id")) for item in items])
    for item in items:
        found = imported.get(str(item.get("id")))
        item["imported"] = found.model_dump() if found else None
    return {"items": items, "total": (data or {}).get("total", len(items)), "limit": limit, "offset": offset}


async def _taken(db: AsyncSession) -> set[str]:
    return set(await queries.strategy_names(db))


def _params(detail: dict[str, Any]) -> ParamsIn | None:
    code = detail.get("code") or ""
    detected = check(code, None).detected if code.strip() else {}
    given = given_params(detail, detected, [])
    if not given:
        return None
    try:
        return ParamsIn(**given)
    except ValueError:
        return None


async def import_strategy(account_id: int, strategy_id: str, request: Request, db: Db) -> ImportedOut:
    account = await _account(db, account_id)
    known = (await _imported(db, [strategy_id])).get(strategy_id)
    if known is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Already imported as “{known.name}”.")
    client = _client(request)
    registration = await _registration(request, db) or {}
    detail = await _with_access(
        request, db, account, lambda access: client.strategy(registration, access, strategy_id)
    )
    if not isinstance(detail, dict) or not detail.get("code"):
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Volrix sent this strategy without its code.")
    body = StrategyIn(
        name=free_name(str(detail.get("title") or ""), await _taken(db)),
        description=str(detail.get("description") or "")[:MAX_DESCRIPTION],
        code=detail["code"],
        params=_params(detail),
    )
    strategy = await add_strategy(db, body, request)
    revision = int(detail.get("revision") or 0)
    await queries.delete_imports_of_strategy(db, strategy.id)
    queries.add_import(
        db,
        VolrixImport(
            strategy_id=strategy.id,
            account_id=account.id,
            volrix_id=strategy_id,
            revision=revision,
            code_sha256=str(detail.get("code_sha256") or "")[:64],
            imported_at=utcnow(),
        ),
    )
    await db.commit()
    return ImportedOut(strategy_id=strategy.id, name=strategy.name, revision=revision)


async def draft_from_file(body: FileIn, db: Db) -> DraftsOut:
    try:
        items, folder = read_file(body.text)
    except DraftError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.message) from None
    taken = await _taken(db)
    source = {"kind": "file", "label": f"Volrix file{f' · {folder}' if folder else ''}"}
    return DraftsOut(drafts=[DraftOut(**draft(item, source, taken)) for item in items], folder=folder)


async def draft_from_link(body: LinkIn, request: Request, db: Db) -> DraftsOut:
    try:
        token = shared_token(body.url)
    except DraftError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.message) from None
    try:
        shared = await _client(request).shared(token)
    except VolrixError as exc:
        if exc.status == status.HTTP_404_NOT_FOUND:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                "No shared strategy at this link. Its author may have turned it off.",
            ) from None
        if exc.status == status.HTTP_429_TOO_MANY_REQUESTS:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, exc.message) from None
        raise _unavailable(exc) from None
    if shared.get("code_hidden") or not isinstance(shared.get("code"), str) or not shared["code"].strip():
        raise HTTPException(status.HTTP_409_CONFLICT, HIDDEN)
    result = draft(shared, {"kind": "link", "label": "Shared link"}, await _taken(db))
    return DraftsOut(drafts=[DraftOut(**result)])


async def draft_from_account(account_id: int, strategy_id: str, request: Request, db: Db) -> DraftsOut:
    account = await _account(db, account_id)
    client = _client(request)
    registration = await _registration(request, db) or {}
    detail = await _with_access(
        request, db, account, lambda access: client.strategy(registration, access, strategy_id)
    )
    if not isinstance(detail, dict) or not detail.get("code"):
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Volrix sent this strategy without its code.")
    label = account.name or account.email or "Volrix account"
    source = {"kind": "account", "label": label, "account_id": account.id, "volrix_id": strategy_id}
    return DraftsOut(drafts=[DraftOut(**draft(detail, source, await _taken(db)))])
