from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import HTTPException, Request, status

from ...database.session import Db, utcnow
from ...database.updates import load_setting, save_setting
from ...exceptions.errors import FieldErrors
from ...schemas.telegram import (
    CHAT_ID,
    TelegramChat,
    TelegramChats,
    TelegramIn,
    TelegramOut,
    TelegramProbe,
    TelegramTestResult,
)
from ..access.auth import session_owner
from ..access.crypto import Vault
from ..updates import TELEGRAM_KEY, post_update
from .alerts import format_message
from .bot import Bot
from .client import Pacer, TelegramClient, TelegramError, deliver, mask
from .config import TelegramConfig, load_config

CONTROL_UPDATES = {
    "read": (
        "info",
        "Telegram can read this instance",
        "The bot answers /status, /strategies, /problems and /accounts from {who}. It can't change anything.",
    ),
    "act": (
        "warning",
        "Telegram can act on this instance",
        "From {who}, the bot can start and stop strategies, pause entries, log accounts in and use the kill "
        "switch, which exits real positions. Each action asks for a tap on Confirm first. Turn it off in "
        "Settings → Telegram.",
    ),
    "off": ("info", "Telegram control turned off", "The bot no longer answers commands."),
}


def _vault(request: Request) -> Vault:
    return request.app.state.vault


def _bot(request: Request) -> Bot | None:
    return getattr(request.app.state, "telegram_bot", None)


@asynccontextmanager
async def _client(request: Request):
    bot = _bot(request)
    if bot is not None:
        yield bot.client
        return
    client = TelegramClient()
    try:
        yield client
    finally:
        await client.aclose()


def _pacer(request: Request) -> Pacer:
    bot = _bot(request)
    return bot.pacer if bot else Pacer()


def _out(config: TelegramConfig, bot: Bot | None) -> TelegramOut:
    state, error = bot.state() if bot else ("off", None)
    if not config.listening:
        state, error = "off", None
    return TelegramOut(
        bot_token_set=bool(config.token),
        bot_token_error=config.token_error,
        chat_id=config.chat_id,
        levels=config.levels,
        enabled=config.enabled,
        control=config.control,
        control_users=config.control_users,
        control_state=state,
        control_error=error,
    )


def _who(config: TelegramConfig) -> str:
    people = list(config.control_users)
    if config.chat_id and not config.chat_id.startswith("-") and config.chat_id not in people:
        people.insert(0, config.chat_id)
    if not people:
        return "nobody yet: add a Telegram user ID"
    return "Telegram user " + ", ".join(people)


async def read_telegram(request: Request, db: Db) -> TelegramOut:
    return _out(await load_config(db, _vault(request)), _bot(request))


async def save_telegram(body: TelegramIn, request: Request, db: Db) -> TelegramOut:
    vault = _vault(request)
    saved = await load_setting(db, TELEGRAM_KEY)
    current = await load_config(db, vault)
    token = body.bot_token or current.token
    chat_id = body.chat_id if body.chat_id is not None else current.chat_id
    levels = body.levels if body.levels is not None else current.levels
    enabled = body.enabled if body.enabled is not None else current.enabled
    control = body.control if body.control is not None else current.control
    users = body.control_users if body.control_users is not None else current.control_users
    changes_control = (
        control != current.control
        or users != current.control_users
        or (current.control != "off" and (chat_id != current.chat_id or (body.bot_token and body.bot_token != current.token)))
    )
    if changes_control:
        await session_owner(request, db)
    errors = {}
    if enabled:
        if not token:
            errors["bot_token"] = "Enter the bot token to turn on Telegram."
        if not chat_id:
            errors["chat_id"] = "Enter the chat ID to turn on Telegram."
        if not levels:
            errors["levels"] = "Choose at least one level to turn on Telegram."
    if control != "off":
        if not token:
            errors["bot_token"] = "Enter the bot token to control Volrix from Telegram."
        if not chat_id:
            errors["chat_id"] = "Enter the chat ID to control Volrix from Telegram."
        elif chat_id.startswith("@"):
            errors["chat_id"] = "Commands need a numeric chat ID, not a @channel name."
        elif chat_id.startswith("-") and not users:
            errors["control_users"] = "In a group, add the Telegram user IDs that may give commands."
    if errors:
        raise FieldErrors(errors)
    value = {
        "bot_token": vault.encrypt({"token": body.bot_token}) if body.bot_token else saved.get("bot_token"),
        "chat_id": chat_id,
        "levels": levels,
        "enabled": enabled,
        "control": control,
        "control_users": users,
    }
    if current.token_error and not body.bot_token:
        value["bot_token"] = None
    await save_setting(db, TELEGRAM_KEY, value)
    config = await load_config(db, vault)
    if control != current.control or (control != "off" and _who(config) != _who(current)):
        level, title, message = CONTROL_UPDATES[control]
        await post_update(
            db, level=level, category="security", title=title, message=message.format(who=_who(config))
        )
    await db.commit()
    bot = _bot(request)
    if bot is not None:
        bot.reload()
    return _out(config, bot)


async def _token(request: Request, db, given: str | None) -> tuple[str, TelegramConfig]:
    config = await load_config(db, _vault(request))
    await db.commit()
    token = given or config.token
    if not token:
        raise FieldErrors({"bot_token": "Enter the bot token first."})
    return token, config


async def find_chats(body: TelegramProbe, request: Request, db: Db) -> TelegramChats:
    token, config = await _token(request, db, body.bot_token)
    bot = _bot(request)
    if bot is not None and bot.polling(token):
        return TelegramChats(chats=[TelegramChat(**chat) for chat in bot.seen_chats()])
    try:
        async with _client(request) as client:
            chats = await client.chats(token)
    except TelegramError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, mask(exc.message, token)) from None
    return TelegramChats(chats=[TelegramChat(**chat) for chat in chats])


async def send_test(body: TelegramProbe, request: Request, db: Db) -> TelegramTestResult:
    token, config = await _token(request, db, body.bot_token)
    chat_id = (body.chat_id or "").strip() or config.chat_id
    if not chat_id or not CHAT_ID.fullmatch(chat_id):
        raise FieldErrors({"chat_id": "Enter the chat ID first, or use Find my chat ID."})
    text = format_message(
        level="info",
        title="Test message from Volrix",
        message="Telegram delivery works. Updates of the levels you chose will arrive here.",
        category="system",
        account=None,
        at=utcnow(),
    )
    try:
        async with _client(request) as client:
            await deliver(client, _pacer(request), token, chat_id, text, attempts=1)
    except TelegramError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, mask(exc.message, token)) from None
    return TelegramTestResult(ok=True, chat_id=chat_id)
