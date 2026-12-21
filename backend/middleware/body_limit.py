from __future__ import annotations

import re

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .replies import http_scope, refuse

KB = 1024
MB = 1024 * KB
STRATEGY_CODE_LIMIT = 2 * MB
VOLRIX_FILE_LIMIT = 9 * MB
LARGER = (
    (re.compile(r"^/api/strategies(?:/\d+|/check)?/?$"), STRATEGY_CODE_LIMIT),
    (re.compile(r"^/api/volrix/drafts/file/?$"), VOLRIX_FILE_LIMIT),
    (re.compile(r"^/api/mcp/?$"), VOLRIX_FILE_LIMIT),
)


def size_text(size: int) -> str:
    return f"{size // MB} MB" if size >= MB else f"{max(1, size // KB)} kB"


def too_large(limit: int) -> str:
    return f"This request is larger than the {size_text(limit)} this address accepts."


class BodyTooLarge(HTTPException):
    def __init__(self, limit: int):
        super().__init__(413, too_large(limit))


class BodyLimit:
    def __init__(self, app: ASGIApp, default: int):
        self.app = app
        self.default = default

    def limit_for(self, path: str) -> int:
        for pattern, limit in LARGER:
            if pattern.match(path):
                return max(limit, self.default)
        return self.default

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not http_scope(scope):
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope.get("path", ""))
        declared = Headers(scope=scope).get("content-length", "").strip()
        if declared.isdigit() and int(declared) > limit:
            await refuse(send, 413, too_large(limit), {"connection": "close"})
            return
        seen = 0
        started = False

        async def counted() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise BodyTooLarge(limit)
            return message

        async def watched(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counted, watched)
        except BodyTooLarge:
            if started:
                raise
            await refuse(send, 413, too_large(limit), {"connection": "close"})
