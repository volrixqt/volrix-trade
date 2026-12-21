from __future__ import annotations

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from ..services.access.client import has_body, is_json, same_origin
from ..services.access.oauth import OPEN_PATHS
from .replies import http_scope, refuse

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
OTHER_SITE = "This request came from another website, so it was refused. Open Volrix Trade and try again there."
JSON_ONLY = "Send the request body as JSON, with Content-Type: application/json."


def has_token(headers: Headers) -> bool:
    return headers.get("authorization", "").strip().lower().startswith("bearer ")


class SameOrigin:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        safe = scope.get("method", "GET").upper() in SAFE_METHODS
        if not http_scope(scope) or safe or scope.get("path", "") in OPEN_PATHS:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if not has_token(headers) and not same_origin(headers):
            await refuse(send, 403, OTHER_SITE)
            return
        if scope.get("path", "").startswith("/api/") and has_body(headers) and not is_json(headers):
            await refuse(send, 415, JSON_ONLY)
            return
        await self.app(scope, receive, send)
