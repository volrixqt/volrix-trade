from __future__ import annotations

import asyncio
import contextlib
import html
import logging
from datetime import datetime

from core.scheduling.autologin import IST
from core.security.text import clean

from ...database import telegram as queries
from ...database.session import ReadSessionLocal, SessionLocal, utcnow
from ..access.crypto import Vault
from ..domain.address import linked
from ..updates import on_posted
from .client import Pacer, TelegramClient, TelegramError, deliver, mask
from .config import load_config

log = logging.getLogger("volrix.telegram")

POLL_SECONDS = 10.0
BATCH = 20
SHORT_CHARS = 280
SHORT_LINES = 4
BODY_CHARS = 900
BODY_LINES = 10
TITLE_CHARS = 160

LEVEL_MARKS = {"info": "🔵", "warning": "🟡", "error": "🟠", "critical": "🔴"}
LEVEL_NAMES = {"info": "Info", "warning": "Warning", "error": "Error", "critical": "Critical"}


def escape(text: str) -> str:
    return html.escape(clean(text), quote=False)


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def trim_body(message: str) -> tuple[str, bool]:
    lines = [line.rstrip() for line in message.strip().splitlines()]
    lines = [line for n, line in enumerate(lines) if line or (n and lines[n - 1])]
    cut = False
    if len(lines) > BODY_LINES:
        hidden = len(lines) - (BODY_LINES - 1)
        lines = [*lines[: BODY_LINES - 1], f"… and {hidden} more lines"]
        cut = True
    body = "\n".join(lines)
    if len(body) > BODY_CHARS:
        body = body[: BODY_CHARS - 1].rstrip() + "…"
        cut = True
    return body, cut


def when(at: datetime, now: datetime) -> str:
    local = at.astimezone(IST)
    clock = local.strftime("%H:%M:%S IST")
    if local.date() == now.astimezone(IST).date():
        return clock
    return f"{local.strftime('%d %b')}, {clock}"


def format_message(
    *,
    level: str,
    title: str,
    message: str,
    category: str,
    account: str | None,
    at: datetime,
    now: datetime | None = None,
    link: str | None = None,
) -> str:
    title = shorten(title.strip() or "Update", TITLE_CHARS)
    lines = [f"{LEVEL_MARKS.get(level, '⚪')} <b>{escape(title)}</b>"]
    body, cut = trim_body(message)
    if body:
        short = len(body) <= SHORT_CHARS and body.count("\n") < SHORT_LINES
        lines.append(escape(body) if short else f"<blockquote expandable>{escape(body)}</blockquote>")
    meta = [LEVEL_NAMES.get(level, level.capitalize()), category.replace("_", " ").capitalize()]
    if account and account.casefold() not in title.casefold():
        meta.append(account)
    meta.append(when(at, now or utcnow()))
    lines.append(f"<i>{escape(' · '.join(meta))}</i>")
    if link:
        label = "Full text in Volrix" if cut else "Open in Volrix"
        lines.append(f'<a href="{html.escape(link, quote=True)}">{label}</a>')
    elif cut:
        lines.append("<i>Full text in Volrix → Updates.</i>")
    return "\n".join(lines)


def updates_link() -> str | None:
    domain = linked()
    return f"https://{domain}/updates" if domain else None


class Sender:
    def __init__(self, vault: Vault, client: TelegramClient | None = None, pacer: Pacer | None = None):
        self.vault = vault
        self.client = client or TelegramClient()
        self.pacer = pacer or Pacer()
        self.wakeup = asyncio.Event()
        on_posted(self.wakeup.set)

    async def run(self) -> None:
        log.info("Telegram sender ready")
        try:
            while True:
                try:
                    await asyncio.wait_for(self.wakeup.wait(), timeout=POLL_SECONDS)
                except TimeoutError:
                    pass
                self.wakeup.clear()
                try:
                    while await self.send_pending():
                        pass
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("Telegram delivery loop failed")
                    await asyncio.sleep(5)
        finally:
            with contextlib.suppress(Exception):
                await self.client.aclose()

    async def send_pending(self) -> int:
        async with ReadSessionLocal() as db:
            config = await load_config(db, self.vault)
            rows = list(await queries.pending_updates(db, BATCH))
            labels = {a.id: a.label for a in await queries.accounts(db)} if rows else {}
        if rows and not config.ready:
            async with SessionLocal() as db:
                for row in rows:
                    stored = await queries.update_by_id(db, row.id)
                    if stored is not None and stored.telegram_status == "pending":
                        stored.telegram_status = "skipped"
                        stored.telegram_error = "Telegram was turned off before this was sent."
                await db.commit()
        if not rows or not config.ready:
            return 0
        link = updates_link()
        for row in rows:
            text = format_message(
                level=row.level,
                title=row.title,
                message=row.message,
                category=row.category,
                account=labels.get(row.account_id) if row.account_id else None,
                at=row.created_at,
                link=link,
            )
            error = None
            try:
                await deliver(
                    self.client, self.pacer, config.token, config.chat_id, text, silent=row.level == "info"
                )
            except TelegramError as exc:
                error = mask(exc.message, config.token)
                log.warning("Telegram delivery of update %s failed: %s", row.id, error)
            async with SessionLocal() as db:
                stored = await queries.update_by_id(db, row.id)
                if stored is not None:
                    stored.telegram_status = "failed" if error else "sent"
                    stored.telegram_sent_at = None if error else utcnow()
                    stored.telegram_error = error
                await db.commit()
        return len(rows)
