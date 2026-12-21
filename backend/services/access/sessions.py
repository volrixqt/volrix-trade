import re

from fastapi import HTTPException, Request, Response, status

from ...database import session_store
from ...database.session import Db
from ...schemas.sessions import RevokedOut, SessionOut
from ..updates import post_update
from .auth import Owner, _clear_session_cookie, current_session_key

BROWSERS = (
    ("Edge", re.compile(r"Edg(e|A|iOS)?/")),
    ("Opera", re.compile(r"OPR/|Opera")),
    ("Samsung Internet", re.compile(r"SamsungBrowser/")),
    ("Firefox", re.compile(r"Firefox/|FxiOS/")),
    ("Chrome", re.compile(r"Chrome/|CriOS/")),
    ("Safari", re.compile(r"Safari/")),
    ("curl", re.compile(r"^curl/")),
    ("Python", re.compile(r"python|httpx|aiohttp", re.IGNORECASE)),
)
SYSTEMS = (
    ("iPhone", re.compile(r"iPhone")),
    ("iPad", re.compile(r"iPad")),
    ("Android", re.compile(r"Android")),
    ("Windows", re.compile(r"Windows")),
    ("ChromeOS", re.compile(r"CrOS")),
    ("macOS", re.compile(r"Macintosh|Mac OS X")),
    ("Linux", re.compile(r"Linux")),
)


def device_name(user_agent: str) -> str:
    browser = next((name for name, pattern in BROWSERS if pattern.search(user_agent)), None)
    system = next((name for name, pattern in SYSTEMS if pattern.search(user_agent)), None)
    if browser and system:
        return f"{browser} on {system}"
    return browser or system or "Unknown device"


def session_out(session: session_store.Session, current: str | None) -> SessionOut:
    return SessionOut(
        id=session.public_id,
        current=session.key == current,
        device=device_name(session.user_agent),
        user_agent=session.user_agent,
        ip=session.ip,
        two_factor=session.two_factor,
        created_at=session.created_at,
        last_seen_at=session.last_seen_at,
        expires_at=session.expires_at,
    )


async def list_sessions(request: Request, owner: Owner) -> list[SessionOut]:
    current = current_session_key(request)
    sessions = await session_store.list_for(request, owner.id)
    rows = [session_out(session, current) for session in sessions]
    return sorted(rows, key=lambda row: (not row.current, -row.last_seen_at.timestamp()))


async def revoke_session(session_id: str, request: Request, owner: Owner, db: Db) -> Response:
    sessions = await session_store.list_for(request, owner.id)
    found = next((s for s in sessions if s.public_id == session_id), None)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This session has already ended.")
    await session_store.revoke(request, owner.id, [found.key])
    await post_update(
        db,
        level="info",
        category="security",
        title=f"Session signed out: {device_name(found.user_agent)}",
        message=f"Last used from {found.ip or 'an unknown address'}.",
    )
    await db.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    if found.key == current_session_key(request):
        _clear_session_cookie(response, request)
    return response


async def revoke_other_sessions(request: Request, owner: Owner, db: Db) -> RevokedOut:
    count = await session_store.revoke_others(request, owner.id, current_session_key(request))
    if count:
        await post_update(
            db,
            level="info",
            category="security",
            title=f"Signed out {count} other session{'s' if count != 1 else ''}",
        )
    await db.commit()
    return RevokedOut(revoked=count)
