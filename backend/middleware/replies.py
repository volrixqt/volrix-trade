from __future__ import annotations

import json
from typing import Any

from brokers.shared.base import failure

from ..schemas.envelope import error_body, http_kind


async def refuse(send, status: int, message: str, headers: dict[str, str] | None = None) -> None:
    body = json.dumps(error_body(message, failure(http_kind(status)))).encode()
    raw: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
    ]
    raw.extend((name.encode(), value.encode()) for name, value in (headers or {}).items())
    await send({"type": "http.response.start", "status": status, "headers": raw})
    await send({"type": "http.response.body", "body": body})


def http_scope(scope: dict[str, Any]) -> bool:
    return scope.get("type") == "http"
