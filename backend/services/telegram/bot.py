from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI

from ...database.session import ReadSessionLocal, SessionLocal
from ..access.crypto import Vault
from ..updates import post_update
from .alerts import Sender, escape
from .client import Buttons, TelegramError, chats_in, deliver, mask
from .commands import (
    ACT_COMMANDS,
    READ_COMMANDS,
    WRITE_DRAIN,
    Api,
    ApiFailed,
    Choice,
    Reply,
    answer,
    describe,
    follow,
)
from .config import TelegramConfig, load_config

log = logging.getLogger("volrix.telegram.bot")

WAIT = 20
IDLE_SECONDS = 15.0
ERROR_SECONDS = 10.0
CONFLICT_SECONDS = 30.0
STALE_SECONDS = 120
FORGET_SECONDS = 600
CHOICE_SECONDS = 180
MAX_CHOICES = 200
MAX_CHATS = 20
COMMAND = re.compile(r"^/([A-Za-z0-9_]{1,32})(?:@[A-Za-z0-9_]{3,64})?(?:\s+(.*))?$", re.S)
STRANGER_COOLDOWN = 3600
MAX_CONCURRENT = 4
DISPATCH_GRACE = 0.25


@dataclass
class Pending:
    choice: Choice
    chat_id: str
    expires: float = 0.0
    group: str = ""


@dataclass
class Seen:
    chats: dict[str, dict[str, Any]] = field(default_factory=dict)

    def add(self, items: list[dict[str, Any]]) -> None:
        for chat in chats_in(items):
            self.chats.pop(chat["id"], None)
            self.chats[chat["id"]] = chat
        while len(self.chats) > MAX_CHATS:
            self.chats.pop(next(iter(self.chats)))


class Bot:
    def __init__(self, app: Any, sender: Sender, *, clock=time.time):
        self.app = app
        self.vault: Vault = sender.vault
        self.client = sender.client
        self.pacer = sender.pacer
        self.api = Api(app)
        self.clock = clock
        self.offset: int | None = None
        self.token: str | None = None
        self.started = clock()
        self.active = False
        self.error: str | None = None
        self.commands_for: tuple[str, str, str] | None = None
        self.pending: dict[str, Pending] = {}
        self.seen = Seen()
        self.changed = asyncio.Event()
        self.semaphore = asyncio.Semaphore(MAX_CONCURRENT)
        self.tasks: set[asyncio.Task] = set()
        self.stranger_until = 0.0

    def state(self) -> tuple[str, str | None]:
        if self.error:
            return "error", self.error
        return ("listening" if self.active else "starting"), None

    def polling(self, token: str) -> bool:
        return self.active and self.token == token

    def seen_chats(self) -> list[dict[str, Any]]:
        return list(reversed(self.seen.chats.values()))

    def reload(self) -> None:
        self.changed.set()

    async def config(self) -> TelegramConfig:
        async with ReadSessionLocal() as db:
            return await load_config(db, self.vault)

    async def close(self) -> None:
        tasks = [task for task in self.tasks if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()
        close_api = getattr(self.api, "close", None)
        if callable(close_api):
            await close_api(WRITE_DRAIN)

    async def run(self) -> None:
        log.info("Telegram bot ready")
        try:
            while True:
                try:
                    await self.step()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("Telegram bot loop failed")
                    await self.pause(ERROR_SECONDS)
        finally:
            await self.close()

    async def pause(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.changed.wait(), timeout=seconds)
        self.changed.clear()

    async def step(self) -> None:
        config = await self.config()
        if not config.listening:
            self.active, self.error, self.offset, self.token = False, None, None, None
            self.pending.clear()
            await self.pause(IDLE_SECONDS)
            return
        if config.token != self.token:
            self.token, self.offset, self.commands_for = config.token, None, None
            self.pending.clear()
            self.started = self.clock()
        await self.publish_commands(config)
        try:
            items = await self.poll(config)
        except TelegramError as exc:
            self.active = False
            self.error = mask(exc.message, config.token)
            if exc.conflict:
                self.error += " Another program reads this bot's messages (or a webhook is set): stop it, or use another bot."
            log.warning("Telegram bot can't read messages: %s", self.error)
            await self.pause(exc.retry_after or (CONFLICT_SECONDS if exc.conflict else ERROR_SECONDS))
            return
        if items is None:
            return
        self.active, self.error = True, None
        self.seen.add(items)
        dispatched: list[asyncio.Task] = []
        for item in items:
            try:
                self.offset = max(self.offset or 0, int(item.get("update_id") or 0) + 1)
            except (TypeError, ValueError):
                continue
            dispatched.append(self._dispatch(config, item))
        if dispatched:
            await asyncio.wait(dispatched, timeout=DISPATCH_GRACE)

    def _is_priority(self, item: dict[str, Any]) -> bool:
        query = item.get("callback_query")
        if isinstance(query, dict):
            kind, _, key = str(query.get("data") or "").partition(":")
            if kind == "x":
                return True
            if kind == "c":
                pending = self.pending.get(key)
                return pending is not None and pending.choice.action == "kill"
            return False
        message = item.get("message")
        if isinstance(message, dict):
            found = COMMAND.match(str(message.get("text") or "").strip())
            return bool(found and found.group(1).lower() == "kill")
        return False

    def _dispatch(self, config: TelegramConfig, item: dict[str, Any]) -> asyncio.Task:
        priority = self._is_priority(item)
        task = asyncio.create_task(self._run_item(config, item, priority))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def _execute_item(self, expected_token: str | None, item: dict[str, Any]) -> None:
        try:
            config = await self.config()
            if not config.listening or config.token != expected_token or config.token != self.token:
                return
            await self.handle(config, item)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Telegram bot couldn't handle an update")

    async def _run_item(self, config: TelegramConfig, item: dict[str, Any], priority: bool) -> None:
        if priority:
            await self._execute_item(config.token, item)
            return
        async with self.semaphore:
            await self._execute_item(config.token, item)

    async def poll(self, config: TelegramConfig) -> list[dict[str, Any]] | None:
        reading = asyncio.create_task(self.client.updates(config.token, self.offset, WAIT))
        changed = asyncio.create_task(self.changed.wait())
        done, _ = await asyncio.wait({reading, changed}, return_when=asyncio.FIRST_COMPLETED)
        if reading not in done:
            reading.cancel()
            with contextlib.suppress(asyncio.CancelledError, TelegramError):
                await reading
            self.changed.clear()
            return None
        changed.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await changed
        self.active = True
        return reading.result()

    async def publish_commands(self, config: TelegramConfig) -> None:
        key = (config.token or "", config.chat_id, config.control)
        if self.commands_for == key:
            return
        commands = list(READ_COMMANDS)
        if config.control == "act":
            commands += ACT_COMMANDS
        try:
            await self.client.set_commands(config.token, commands, config.chat_id)
            self.commands_for = key
        except TelegramError as exc:
            log.info("Couldn't set the bot's command menu: %s", mask(exc.message, config.token))

    async def handle(self, config: TelegramConfig, item: dict[str, Any]) -> None:
        if isinstance(item.get("callback_query"), dict):
            await self.on_button(config, item["callback_query"])
        elif isinstance(item.get("message"), dict):
            await self.on_message(config, item["message"])

    async def say(self, config: TelegramConfig, reply: Reply, *, reply_to: int | None = None) -> None:
        buttons, group = self.buttons(config.chat_id, reply)
        try:
            await deliver(
                self.client,
                self.pacer,
                config.token,
                config.chat_id,
                reply.text,
                buttons=buttons,
                reply_to=reply_to,
                attempts=2,
            )
        except TelegramError:
            self.forget(group)
            raise

    async def edit(self, config: TelegramConfig, message_id: int, reply: Reply) -> None:
        buttons, group = self.buttons(config.chat_id, reply)
        try:
            await self.client.edit(config.token, config.chat_id, message_id, reply.text, buttons=buttons)
        except TelegramError as exc:
            self.forget(group)
            log.info("Couldn't edit a bot message: %s", mask(exc.message, config.token))
            await self.say(config, reply)

    def buttons(self, chat_id: str, reply: Reply) -> tuple[Buttons | None, str]:
        group = secrets.token_urlsafe(6)
        if not reply.choices:
            return None, group
        self.prune()
        rows: Buttons = []
        for row in reply.choices:
            rows.append([(choice.label, "c:" + self.remember(chat_id, choice, group)) for choice in row])
        if reply.cancel:
            rows.append([("Cancel", "x:" + group)])
        return rows, group

    def remember(self, chat_id: str, choice: Choice, group: str) -> str:
        key = secrets.token_urlsafe(9)
        self.pending[key] = Pending(choice, chat_id, self.clock() + CHOICE_SECONDS, group)
        return key

    def forget(self, group: str) -> None:
        for key in [key for key, pending in self.pending.items() if pending.group == group]:
            del self.pending[key]

    def prune(self) -> None:
        now = self.clock()
        for key in [key for key, pending in self.pending.items() if pending.expires < now]:
            del self.pending[key]
        while len(self.pending) > MAX_CHOICES:
            self.pending.pop(next(iter(self.pending)))

    async def on_message(self, config: TelegramConfig, message: dict[str, Any]) -> None:
        chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
        sender = message.get("from") if isinstance(message.get("from"), dict) else {}
        chat_id, user_id = str(chat.get("id") or ""), str(sender.get("id") or "")
        text = str(message.get("text") or "").strip()
        found = COMMAND.match(text)
        if chat_id != config.chat_id:
            if found:
                await self.stranger(sender, chat, found.group(1))
            return
        if not found:
            if chat.get("type") == "private" and config.allowed(user_id):
                await self.say(config, Reply("Send /help to see what I can do."))
            return
        command, argument = found.group(1).lower(), (found.group(2) or "").strip()[:80]
        if not config.allowed(user_id):
            await self.say(
                config,
                Reply(
                    f"Only allowed people can give me commands. Your Telegram user ID is <code>{escape(user_id)}</code>: "
                    "the owner can add it in Settings → Telegram."
                ),
                reply_to=message.get("message_id"),
            )
            await self.stranger(sender, chat, command, in_chat=True)
            return
        sent = message.get("date")
        if isinstance(sent, int) and sent < max(self.started, self.clock() - STALE_SECONDS) - 5:
            if sent >= self.clock() - FORGET_SECONDS:
                await self.say(
                    config,
                    Reply(f"I was offline when you sent /{escape(command)}, so I skipped it. Send it again."),
                    reply_to=message.get("message_id"),
                )
            return
        try:
            reply = await answer(self.api, command, argument, config.control)
        except ApiFailed as exc:
            reply = Reply(f"⚠️ Volrix couldn't do that: {escape(exc.message)}")
        await self.say(config, reply)

    async def on_button(self, config: TelegramConfig, query: dict[str, Any]) -> None:
        query_id = str(query.get("id") or "")
        sender = query.get("from") if isinstance(query.get("from"), dict) else {}
        message = query.get("message") if isinstance(query.get("message"), dict) else {}
        chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
        chat_id, user_id = str(chat.get("id") or ""), str(sender.get("id") or "")
        message_id = message.get("message_id")
        data = str(query.get("data") or "")
        if chat_id != config.chat_id or not config.allowed(user_id):
            await self.acknowledge(config, query_id, "You can't use these buttons.")
            return
        kind, _, key = data.partition(":")
        if kind == "x":
            self.forget(key)
            await self.acknowledge(config, query_id, "Cancelled")
            if isinstance(message_id, int):
                await self.edit(config, message_id, Reply("Cancelled."))
            return
        self.prune()
        pending = self.pending.pop(key, None) if kind == "c" else None
        if pending is None or pending.chat_id != chat_id:
            await self.acknowledge(config, query_id, "This choice expired. Send the command again.")
            if isinstance(message_id, int):
                with contextlib.suppress(TelegramError):
                    await self.client.edit(
                        config.token, chat_id, message_id, "This choice expired. Send the command again."
                    )
            return
        self.forget(pending.group)
        choice = pending.choice
        acting = not choice.action.startswith("ask_")
        if acting and config.control != "act":
            await self.acknowledge(config, query_id, "Actions are off for this bot.")
            return
        await self.acknowledge(config, query_id, "Working…" if acting else "")
        if acting and isinstance(message_id, int):
            with contextlib.suppress(TelegramError):
                await self.client.edit(config.token, chat_id, message_id, f"⏳ {escape(describe(choice))}…")
        try:
            reply = await follow(self.api, choice)
        except ApiFailed as exc:
            reply = Reply(f"⚠️ {escape(describe(choice))} failed: {escape(exc.message)}")
        if acting:
            await self.audit(choice, sender, reply)
        if isinstance(message_id, int):
            await self.edit(config, message_id, reply)
        else:
            await self.say(config, reply)

    async def acknowledge(self, config: TelegramConfig, query_id: str, text: str) -> None:
        if not query_id:
            return
        with contextlib.suppress(TelegramError):
            await self.client.answer(config.token, query_id, text)

    async def audit(self, choice: Choice, sender: dict[str, Any], reply: Reply) -> None:
        who = person(sender)
        failed = reply.text.startswith("⚠️")
        async with SessionLocal() as db:
            await post_update(
                db,
                level="warning" if failed else "info",
                category="security",
                title=f"Telegram: {describe(choice)}" + (" failed" if failed else ""),
                message=f"Confirmed in Telegram by {who}.",
            )
            await db.commit()

    async def stranger(
        self, sender: dict[str, Any], chat: dict[str, Any], command: str, *, in_chat: bool = False
    ) -> None:
        now = self.clock()
        if now < self.stranger_until:
            return
        self.stranger_until = now + STRANGER_COOLDOWN
        user_id = str(sender.get("id") or "?")
        where = "your chat" if in_chat else f"chat {chat.get('id')}"
        try:
            async with SessionLocal() as db:
                await post_update(
                    db,
                    level="warning",
                    category="security",
                    title="Someone else sent your Telegram bot a command",
                    message=(
                        f"{person(sender)} sent /{command} in {where}. The bot didn't run it. If it was you, add user ID "
                        f"{user_id} under Settings → Telegram → Who can give commands."
                    ),
                    dedupe_key="telegram:stranger",
                    cooldown=STRANGER_COOLDOWN,
                )
                await db.commit()
        except Exception:
            self.stranger_until = 0.0
            raise


def person(sender: dict[str, Any]) -> str:
    name = " ".join(str(part) for part in (sender.get("first_name"), sender.get("last_name")) if part)
    if sender.get("username"):
        name = f"{name} (@{sender['username']})" if name else f"@{sender['username']}"
    return f"{name or 'Telegram user'} [ID {sender.get('id')}]"


def start(app: FastAPI) -> tuple[asyncio.Task, asyncio.Task]:
    sender = Sender(app.state.vault)
    app.state.telegram = sender
    app.state.telegram_bot = Bot(app, sender)
    return (
        asyncio.create_task(sender.run(), name="telegram"),
        asyncio.create_task(app.state.telegram_bot.run(), name="telegram-bot"),
    )
