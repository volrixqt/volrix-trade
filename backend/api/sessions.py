from fastapi import APIRouter, Request, Response, status

from ..database.session import Db
from ..schemas.sessions import RevokedOut, SessionOut
from ..services.access import sessions
from ..services.access.auth import Owner

router = APIRouter(prefix="/api/auth/sessions")


@router.get("")
async def list_sessions(request: Request, owner: Owner) -> list[SessionOut]:
    return await sessions.list_sessions(request, owner)


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_session(session_id: str, request: Request, owner: Owner, db: Db) -> Response:
    return await sessions.revoke_session(session_id, request, owner, db)


@router.post("/revoke-others")
async def revoke_other_sessions(request: Request, owner: Owner, db: Db) -> RevokedOut:
    return await sessions.revoke_other_sessions(request, owner, db)
