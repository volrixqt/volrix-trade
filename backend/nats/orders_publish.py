from __future__ import annotations

import logging

import nats.js.errors
from fastapi import HTTPException, Request, status

from core.messaging.messaging import encode

log = logging.getLogger("volrix.orders")

PUBLISH_ATTEMPTS = 3
PUBLISH_TIMEOUT = 3.0
NOT_SENT = "The order engine isn't reachable right now. Nothing was sent."


class Unreceived(Exception):
    pass


async def _publish(request: Request, subject: str, payload: dict, msg_id: str) -> None:
    messaging = request.app.state.messaging
    if not messaging.connected:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The order engine isn't reachable (NATS is down). Nothing was sent.",
        )
    for attempt in range(1, PUBLISH_ATTEMPTS + 1):
        try:
            await messaging.nc.jetstream().publish(
                subject, encode(payload), headers={"Nats-Msg-Id": msg_id}, timeout=PUBLISH_TIMEOUT
            )
            return
        except (nats.js.errors.APIError, nats.js.errors.NoStreamResponseError) as exc:
            log.warning("NATS refused %s: %s", subject, exc)
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NOT_SENT) from None
        except Exception as exc:
            log.warning("Couldn't confirm %s (attempt %d): %s", subject, attempt, exc)
    raise Unreceived(subject)
