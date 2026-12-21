from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from ...config.settings import settings
from ...schemas.telegram import TOKEN

log = logging.getLogger("volrix.telegram")

TIMEOUT = httpx.Timeout(15, connect=10)
INTERVAL = 1.0
ATTEMPTS = 3
MAX_RETRY_AFTER = 120.0

Buttons = list[list[tuple[str, str]]]


class TelegramError(Exception):
    def __init__(
        self,
        message: str,
        *,
        transient: bool = False,
        retry_after: float | None = None,
        conflict: bool = False,
    ):
        super().__init__(message)
        self.message = message
        self.transient = transient
        self.retry_after = retry_after
        self.conflict = conflict


def mask(text: str, token: str | None) -> str:
    if token:
        text = text.replace(token, "<bot token>")
        _, _, secret = token.partition(":")
        if secret:
            text = text.replace(secret, "<bot token>")
    return TOKEN.sub("<bot token>", text)


def keyboard(buttons: Buttons | None) -> dict[str, Any]:
    rows = [[{"text": label, "callback_data": data} for label, data in row] for row in buttons or []]
    return {"inline_keyboard": rows}


class TelegramClient:
    def __init__(self, base_url: str | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = (base_url or settings.telegram_api_url).rstrip("/")
        self.transport = transport
        self._client: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def _http(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None or self._client.is_closed or self._loop is not loop:
            self._client = httpx.AsyncClient(
                transport=self.transport,
                timeout=TIMEOUT,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
            self._loop = loop
        return self._client

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        self._loop = None
        if client is not None and not client.is_closed:
            await client.aclose()

    async def call(
        self, token: str, method: str, payload: dict[str, Any], *, limits: httpx.Timeout = TIMEOUT
    ) -> Any:
        url = f"{self.base_url}/bot{token}/{method}"
        try:
            response = await self._http().post(url, json=payload, timeout=limits)
        except httpx.TimeoutException:
            raise TelegramError("Telegram didn't respond in time.", transient=True) from None
        except httpx.HTTPError as exc:
            raise TelegramError(
                mask(f"Couldn't reach Telegram ({type(exc).__name__}).", token), transient=True
            ) from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if response.is_success and body.get("ok"):
            return body.get("result")
        description = mask(str(body.get("description") or f"HTTP {response.status_code}"), token)
        if response.status_code == 429:
            parameters = body.get("parameters") if isinstance(body.get("parameters"), dict) else {}
            try:
                retry_after = float(parameters.get("retry_after") or 1)
            except (TypeError, ValueError):
                retry_after = 1.0
            raise TelegramError(
                f"Telegram is rate limiting ({description}).", transient=True, retry_after=retry_after
            )
        if response.status_code == 401 or response.status_code == 404:
            raise TelegramError("Telegram didn't accept the bot token.")
        if response.status_code == 409:
            raise TelegramError(f"Telegram refused: {description}", conflict=True)
        if response.status_code >= 500:
            raise TelegramError(f"Telegram had a problem: {description}", transient=True)
        raise TelegramError(f"Telegram refused the message: {description}")

    async def send(
        self,
        token: str,
        chat_id: str,
        text: str,
        *,
        silent: bool = False,
        buttons: Buttons | None = None,
        reply_to: int | None = None,
    ) -> Any:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if silent:
            payload["disable_notification"] = True
        if buttons:
            payload["reply_markup"] = keyboard(buttons)
        if reply_to:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        return await self.call(token, "sendMessage", payload)

    async def edit(
        self, token: str, chat_id: str, message_id: int, text: str, *, buttons: Buttons | None = None
    ) -> Any:
        return await self.call(
            token,
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": keyboard(buttons),
            },
        )

    async def answer(self, token: str, callback_id: str, text: str = "") -> Any:
        return await self.call(
            token, "answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190]}
        )

    async def updates(self, token: str, offset: int | None, wait: int) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": wait, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = offset
        result = await self.call(token, "getUpdates", payload, limits=httpx.Timeout(wait + 15, connect=10))
        return [item for item in result if isinstance(item, dict)] if isinstance(result, list) else []

    async def set_commands(self, token: str, commands: list[tuple[str, str]], chat_id: str) -> Any:
        return await self.call(
            token,
            "setMyCommands",
            {
                "commands": [{"command": name, "description": text} for name, text in commands],
                "scope": {"type": "chat", "chat_id": chat_id},
            },
        )

    async def chats(self, token: str) -> list[dict[str, Any]]:
        result = await self.call(token, "getUpdates", {"timeout": 0, "allowed_updates": []})
        return chats_in(result if isinstance(result, list) else [])


def chats_in(items: list[Any]) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        for key in (
            "message",
            "edited_message",
            "channel_post",
            "my_chat_member",
            "chat_member",
            "callback_query",
        ):
            entry = item.get(key)
            if key == "callback_query" and isinstance(entry, dict):
                entry = entry.get("message")
            chat = entry.get("chat") if isinstance(entry, dict) else None
            if not isinstance(chat, dict) or chat.get("id") is None:
                continue
            name = chat.get("title") or " ".join(
                part for part in (chat.get("first_name"), chat.get("last_name")) if part
            )
            if not name and chat.get("username"):
                name = f"@{chat['username']}"
            found[str(chat["id"])] = {
                "id": str(chat["id"]),
                "type": str(chat.get("type") or ""),
                "name": name or str(chat["id"]),
            }
    return list(found.values())


class Pacer:
    def __init__(
        self,
        interval: float = INTERVAL,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.interval = interval
        self.clock = clock
        self.sleep = sleep
        self.last: dict[str, float] = {}
        self.blocked_until: dict[str, float] = {}
        self.lock = asyncio.Lock()

    async def wait(self, chat_id: str) -> None:
        now = self.clock()
        ready = max(self.last.get(chat_id, -1e18) + self.interval, self.blocked_until.get(chat_id, 0.0))
        if ready > now:
            await self.sleep(ready - now)
        self.last[chat_id] = self.clock()

    def block(self, chat_id: str, seconds: float) -> None:
        self.blocked_until[chat_id] = self.clock() + seconds


async def deliver(
    client: TelegramClient,
    pacer: Pacer,
    token: str,
    chat_id: str,
    text: str,
    *,
    silent: bool = False,
    buttons: Buttons | None = None,
    reply_to: int | None = None,
    attempts: int = ATTEMPTS,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> Any:
    sleep = sleep or pacer.sleep
    failures = 0
    limited = 0
    while True:
        async with pacer.lock:
            await pacer.wait(chat_id)
            try:
                return await client.send(
                    token, chat_id, text, silent=silent, buttons=buttons, reply_to=reply_to
                )
            except TelegramError as exc:
                if exc.retry_after is not None and limited < 5:
                    limited += 1
                    wait = min(max(exc.retry_after, 1.0), MAX_RETRY_AFTER)
                    pacer.block(chat_id, wait)
                    log.warning("Telegram asked to wait %.0f s", wait)
                    continue
                failures += 1
                if not exc.transient or failures >= attempts:
                    raise
        await sleep(2.0**failures)
