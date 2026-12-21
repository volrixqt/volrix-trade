from __future__ import annotations

import asyncio
import logging
from typing import Any

from brokers.shared.base import IST
from core.messaging.messaging import decode, encode
from core.security import signing
from core.system.process import figure

from ..orders.core import Engine
from .publisher import Publisher

log = logging.getLogger("volrix.engine")


def book_handler(engine: Engine):
    running: set[asyncio.Task] = set()

    async def answer(message) -> None:
        if not signing.accepted(message, signing.MAX_AGE, "book request"):
            await message.respond(encode({"state": "error", "error": signing.NOT_SIGNED}))
            return
        try:
            data = decode(message.data)
            account_id = int(data["account_id"])
            kind = str(data.get("kind") or "orders")
            max_age = min(max(float(data.get("max_age_ms", 1000)), 0.0), 60_000.0) / 1000
        except (KeyError, TypeError, ValueError):
            await message.respond(encode({"state": "error", "error": "Bad book request."}))
            return
        try:
            reply = await engine.book.read(account_id, kind, max_age)
        except Exception:
            log.exception("Book request for account %s failed", account_id)
            reply = {"account_id": account_id, "kind": kind, "state": "error", "error": "The engine failed."}
        try:
            await message.respond(encode(reply))
        except Exception as exc:
            log.warning("Couldn't answer a book request (%s)", type(exc).__name__)

    async def on_request(message) -> None:
        task = asyncio.create_task(answer(message), name="book request")
        running.add(task)
        task.add_done_callback(running.discard)

    return on_request


def command_signed(message: Any, data: dict[str, Any], publisher: Publisher) -> bool:
    return command_stamp(message, data, publisher)[0]


def command_stamp(message: Any, data: dict[str, Any], publisher: Publisher) -> tuple[bool, float | None]:
    if signing.verified(message):
        return True, signing.signed_at(message)
    if signing.accepted(message, what="order command"):
        return True, None
    refuse_unsigned(publisher, message.subject, data)
    return False, None


async def handle_command(engine: Engine, message: Any, data: dict[str, Any], signed_at: float | None) -> None:
    subject = message.subject
    intent_id = str(data.get("intent_id") or "")
    if subject.startswith("orders.cmd.intent."):
        engine.accept(data, signed_at)
    elif subject.startswith("orders.cmd.modify."):
        engine.in_order(intent_id, lambda: engine.modify(data, signed_at), f"modify {intent_id[:64]}")
    elif subject.startswith("orders.cmd.cancel.") and data.get("all") is True:
        account_id = subject.rsplit(".", 1)[-1]
        if account_id.isdigit():
            engine.cancel_open(int(account_id), signed_at)
    elif subject.startswith("orders.cmd.cancel.") and data.get("not_placed"):
        if not engine.not_placed(intent_id):
            log.info("Nothing unconfirmed to mark for %s", data.get("intent_id"))
    elif subject.startswith("orders.cmd.cancel."):
        engine.in_order(intent_id, lambda: cancel(engine, intent_id, signed_at), f"cancel {intent_id[:64]}")


async def cancel(engine: Engine, intent_id: str, signed_at: float | None) -> None:
    if not await engine.cancel(intent_id, signed_at):
        log.info("Nothing to cancel for %s", intent_id[:64])


def refuse_unsigned(publisher: Publisher, subject: str, data: dict[str, Any]) -> None:
    log.error("Refused an unsigned order command on %s (intent %s)", subject, data.get("intent_id"))
    publisher.alert(
        {
            "level": "critical",
            "category": "orders",
            "title": "Order command refused: not signed by a Volrix service",
            "message": (
                f"The engine ignored a command on {subject}. Only the backend and the leg handler can send "
                "orders, and both need the same VOLRIX_SERVICE_KEY as the engine (docs/security.md)."
            ),
            "dedupe_key": f"orders:unsigned:{subject}",
            "cooldown": 600,
        }
    )


def engine_figures(engine: Engine) -> list[dict[str, Any]]:
    parents = list(engine.parents.values())
    today = engine.today()
    return [
        figure("open orders", sum(1 for parent in parents if not parent.final)),
        figure(
            "orders today", sum(1 for parent in parents if parent.created_at.astimezone(IST).date() == today)
        ),
    ]
