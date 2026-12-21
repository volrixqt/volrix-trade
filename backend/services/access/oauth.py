from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from datetime import timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from ...database import oauth as queries
from ...database.session import Db, utcnow
from ...models import OAuthClient, OAuthCode
from ...schemas.oauth import (
    AuthorizeIn,
    AuthorizeOut,
    AuthorizeQuery,
    ClientIn,
    ClientOut,
    RedirectOut,
    loopback,
)
from . import tokens
from .auth import FULL, MCP_PATH, READ, SessionOwner
from .client import client_address, is_json, request_origin
from .security import hash_token
from .two_factor import confirm_owner

AUTHORIZE_PAGE = "/oauth/authorize"
TOKEN_PATH = "/oauth/token"
REGISTER_PATH = "/oauth/register"
OPEN_PATHS = frozenset({TOKEN_PATH, REGISTER_PATH})
SCOPES = [READ, FULL]
CODE_LIFETIME = timedelta(minutes=5)
UNCLAIMED_FOR = timedelta(hours=24)
MAX_UNCLAIMED = 100
MAX_UNCLAIMED_PER_ADDRESS = 10
MAX_FORM_BYTES = 16_384
VERIFIER = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{43}$")
CORS = {"Access-Control-Allow-Origin": "*"}
PREFLIGHT = {
    **CORS,
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization, MCP-Protocol-Version",
    "Access-Control-Max-Age": "86400",
}
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
UNKNOWN_CLIENT = "This assistant isn't registered here, or its registration expired. Start connecting again in the assistant."
UNKNOWN_REDIRECT = (
    "This return address isn't one the assistant registered, so Volrix Trade won't send you there."
)


def protected_resource(request: Request) -> JSONResponse:
    here = request_origin(request.headers)
    return JSONResponse(
        {
            "resource": f"{here}{MCP_PATH}",
            "authorization_servers": [here],
            "scopes_supported": SCOPES,
            "bearer_methods_supported": ["header"],
            "resource_name": "Volrix Trade",
        },
        headers=CORS,
    )


def authorization_server(request: Request) -> JSONResponse:
    here = request_origin(request.headers)
    return JSONResponse(
        {
            "issuer": here,
            "authorization_endpoint": f"{here}{AUTHORIZE_PAGE}",
            "token_endpoint": f"{here}{TOKEN_PATH}",
            "registration_endpoint": f"{here}{REGISTER_PATH}",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "scopes_supported": SCOPES,
        },
        headers=CORS,
    )


def preflight() -> Response:
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=PREFLIGHT)


def oauth_error(
    code: str, description: str, status_code: int = 400, headers: dict | None = None
) -> JSONResponse:
    return JSONResponse(
        {"error": code, "error_description": description},
        status_code=status_code,
        headers={**CORS, **NO_STORE, **(headers or {})},
    )


def _registration_error(exc: ValidationError) -> JSONResponse:
    first = exc.errors()[0]
    where = str(first["loc"][0]) if first["loc"] else ""
    context = first.get("ctx", {}).get("error")
    message = str(context) if first["type"] == "value_error" and context else f"{where}: {first['msg']}"
    code = "invalid_redirect_uri" if where == "redirect_uris" else "invalid_client_metadata"
    return oauth_error(code, message)


async def register(request: Request, db: Db) -> JSONResponse:
    if not is_json(request.headers):
        return oauth_error("invalid_client_metadata", "Send the client metadata as JSON.")
    try:
        payload = json.loads(await request.body())
    except ValueError:
        return oauth_error("invalid_client_metadata", "The body isn't valid JSON.")
    if not isinstance(payload, dict):
        return oauth_error("invalid_client_metadata", "Send the client metadata as a JSON object.")
    try:
        body = ClientIn.model_validate(payload)
    except ValidationError as exc:
        return _registration_error(exc)
    now = utcnow()
    address = client_address(request)
    await queries.delete_unclaimed_clients(db, now - UNCLAIMED_FOR)
    crowded = await queries.unclaimed_clients_from(db, address) >= MAX_UNCLAIMED_PER_ADDRESS
    if crowded or await queries.unclaimed_client_count(db) >= MAX_UNCLAIMED:
        await db.commit()
        return oauth_error(
            "temporarily_unavailable",
            "Too many assistants registered here without being approved. Try again later.",
            status.HTTP_429_TOO_MANY_REQUESTS,
            {"Retry-After": "3600"},
        )
    row = OAuthClient(
        client_id=secrets.token_urlsafe(24),
        name=body.client_name,
        redirect_uris=body.redirect_uris,
        address=address[:64],
        created_at=now,
    )
    queries.add_client(db, row)
    await db.commit()
    out = ClientOut(
        client_id=row.client_id,
        client_name=row.name,
        redirect_uris=row.redirect_uris,
        client_id_issued_at=int(now.timestamp()),
    )
    return JSONResponse(out.model_dump(), status_code=status.HTTP_201_CREATED, headers={**CORS, **NO_STORE})


def _without_port(uri: str) -> tuple[str, str, str, str]:
    parts = urlsplit(uri)
    return parts.scheme, (parts.hostname or "").lower(), parts.path, parts.query


def registered(client: OAuthClient, uri: str) -> bool:
    if uri in client.redirect_uris:
        return True
    parts = urlsplit(uri)
    if parts.scheme != "http" or not loopback((parts.hostname or "").lower()):
        return False
    return any(_without_port(uri) == _without_port(known) for known in client.redirect_uris)


def with_params(uri: str, **params: str) -> str:
    parts = urlsplit(uri)
    extra = urlencode({name: value for name, value in params.items() if value})
    query = f"{parts.query}&{extra}" if parts.query and extra else parts.query or extra
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


async def _client(db: Db, client_id: str, redirect_uri: str) -> OAuthClient:
    client = await queries.client_by_id(db, client_id) if client_id else None
    if client is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, UNKNOWN_CLIENT)
    if not redirect_uri or not registered(client, redirect_uri):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, UNKNOWN_REDIRECT)
    return client


def _problem(query: AuthorizeQuery) -> str | None:
    if query.response_type != "code":
        return "The assistant asked for an unsupported response type; only response_type=code works."
    if query.code_challenge_method != "S256":
        return "The assistant didn't use PKCE with S256, which this server requires."
    if not CHALLENGE.match(query.code_challenge):
        return "The assistant's PKCE code challenge is missing or malformed."
    return None


def requested_scope(text: str) -> str | None:
    asked = set(text.split())
    return FULL if FULL in asked else READ if READ in asked else None


def _host(uri: str) -> str:
    parts = urlsplit(uri)
    return parts.netloc.rpartition("@")[2]


async def check_authorize(query: AuthorizeQuery, db: Db, owner: SessionOwner) -> AuthorizeOut:
    client = await _client(db, query.client_id, query.redirect_uri)
    problem = _problem(query)
    error = "invalid_request" if problem else "access_denied"
    deny = with_params(query.redirect_uri, error=error, error_description=problem or "", state=query.state)
    return AuthorizeOut(
        client_name=client.name,
        redirect_host=_host(query.redirect_uri),
        requested_scope=requested_scope(query.scope),
        deny=deny,
        problem=problem,
    )


async def authorize(body: AuthorizeIn, request: Request, db: Db, owner: SessionOwner) -> RedirectOut:
    client = await _client(db, body.client_id, body.redirect_uri)
    problem = _problem(body)
    if problem:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, problem)
    replacing = client.token_id
    await confirm_owner(request, db, owner, body.password, body.code)
    await tokens.check_room(db, owner.id, replacing)
    now = utcnow()
    code = secrets.token_urlsafe(32)
    await queries.delete_expired_codes(db, now)
    queries.add_code(
        db,
        OAuthCode(
            code_hash=hash_token(code),
            client_id=body.client_id,
            user_id=owner.id,
            redirect_uri=body.redirect_uri,
            code_challenge=body.code_challenge,
            scope=body.access,
            created_at=now,
            expires_at=now + CODE_LIFETIME,
        ),
    )
    claimed = await _client(db, body.client_id, body.redirect_uri)
    claimed.last_used_at = now
    await db.commit()
    return RedirectOut(redirect=with_params(body.redirect_uri, code=code, state=body.state))


async def _form(request: Request) -> dict[str, str] | JSONResponse:
    kind = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if kind != "application/x-www-form-urlencoded":
        return oauth_error("invalid_request", "Send the token request as application/x-www-form-urlencoded.")
    raw = await request.body()
    if len(raw) > MAX_FORM_BYTES:
        return oauth_error("invalid_request", "The token request is too large.")
    try:
        pairs = parse_qsl(raw.decode(), keep_blank_values=True, strict_parsing=bool(raw))
    except (UnicodeDecodeError, ValueError):
        return oauth_error("invalid_request", "The token request isn't a valid form.")
    form = dict(pairs)
    if len(form) != len(pairs):
        return oauth_error("invalid_request", "A parameter was sent more than once.")
    return form


def verifier_matches(verifier: str, expected: str) -> bool:
    if not VERIFIER.match(verifier):
        return False
    digest = hashlib.sha256(verifier.encode()).digest()
    made = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return hmac.compare_digest(made, expected)


async def token(request: Request, db: Db) -> JSONResponse:
    form = await _form(request)
    if isinstance(form, JSONResponse):
        return form
    if form.get("grant_type") != "authorization_code":
        return oauth_error("unsupported_grant_type", "Only grant_type=authorization_code is supported.")
    missing = [name for name in ("code", "redirect_uri", "client_id", "code_verifier") if not form.get(name)]
    if missing:
        return oauth_error("invalid_request", f"Missing {', '.join(missing)}.")
    client = await queries.client_by_id(db, form["client_id"])
    if client is None:
        await db.commit()
        return oauth_error("invalid_client", UNKNOWN_CLIENT, status.HTTP_401_UNAUTHORIZED)
    code_hash = hash_token(form["code"])
    row = await queries.code_by_hash(db, code_hash)
    issued = (
        (row.client_id, row.user_id, row.redirect_uri, row.code_challenge, row.scope, row.expires_at)
        if row
        else None
    )
    taken = (await queries.take_code(db, code_hash)).rowcount if issued else 0
    await db.commit()
    if issued is None or taken != 1:
        return oauth_error("invalid_grant", "This code isn't valid or was already used.")
    client_id, user_id, redirect_uri, code_challenge, scope, expires_at = issued
    now = utcnow()
    if client_id != client.client_id:
        return oauth_error("invalid_grant", "This code was issued to another client.")
    if expires_at <= now:
        return oauth_error("invalid_grant", "This code expired. Approve the assistant again.")
    if redirect_uri != form["redirect_uri"]:
        return oauth_error("invalid_grant", "redirect_uri doesn't match the one the code was issued for.")
    if not verifier_matches(form["code_verifier"], code_challenge):
        return oauth_error("invalid_grant", "The PKCE code verifier doesn't match.")
    name = f"{client.name} (OAuth)"
    replacing, client.token_id = client.token_id, None
    try:
        minted, secret = await tokens.mint_token(
            db,
            user_id,
            name,
            scope,
            note=f" You approved it for {client.name} when it connected over MCP.",
            replacing=replacing,
        )
    except HTTPException as exc:
        await db.rollback()
        return oauth_error("invalid_grant", str(exc.detail))
    client.token_id = minted.id
    client.last_used_at = now
    await db.commit()
    return JSONResponse(
        {"access_token": secret, "token_type": "Bearer", "scope": scope},
        headers={**CORS, **NO_STORE},
    )
