import time

from .replies import http_scope, refuse


class SoftwareMaintenance:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if not http_scope(scope) or scope["method"] in {"GET", "HEAD", "OPTIONS"}:
            return await self.app(scope, receive, send)
        state = scope["app"].state
        if state.upgrade_until > time.monotonic():
            return await refuse(send, 503, "Software update in progress. Reconnect shortly.")
        state.software_writes += 1
        try:
            await self.app(scope, receive, send)
        finally:
            state.software_writes -= 1
