from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import time
from collections import Counter, deque
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus
from websockets.typing import Subprotocol

from ...config.settings import settings
from ...database import volrix as queries
from ...database.session import SessionLocal, utcnow
from ...mcp import chat
from ...models import VolrixAccount, VolrixChatAction
from . import session
from .client import VolrixError

log = logging.getLogger("volrix.chat")

PATH = "/live/v1/relay"
SUBPROTOCOL = Subprotocol("volrix-relay.v1")
MAX_FRAME = 1 << 20
MAX_CALLS = 8
KEEP_ACTIONS = 5000
KEEP_DAYS = 30
PRUNE_EVERY = 100
TOO_LARGE = "Result too large"
HELLO_SLOW = 5.0
COUNTED = ("initialize", "notifications/initialized", "ping", "tools/list", "search_tools", "get_tools")

OFF = "off"
CONNECTING = "connecting"
SETUP = "setup"
READY = "ready"
OFFLINE = "offline"
RECONNECT = "reconnect"
STOPPED = "stopped"

REPLACED_NOTE = "Another copy of Volrix Trade took over this connection."
BUG_NOTE = "Volrix didn't accept this instance's hello ({code}). Update Volrix Trade."
OLD_HELLO_STOP = BUG_NOTE.format(code=4408)
UNREACHABLE = "Couldn't reach Volrix"
FLOODED = "Too many messages from Volrix"
CLOSE_NOTES = {
    1000: "Volrix closed the connection",
    1001: "Volrix is restarting",
    1006: "The connection dropped",
    1008: FLOODED,
    1011: "Volrix had an error",
    1012: "Volrix is restarting",
    1013: "Volrix is busy",
    4408: "Volrix timed out waiting for this instance's hello; reconnecting",
}


def relay_url(base: str) -> str:
    scheme, _, rest = base.partition("://")
    return f"{'wss' if scheme == 'https' else 'ws'}://{rest.rstrip('/')}{PATH}"


@dataclass
class Timing:
    first: float = 1.0
    cap: float = 60.0
    stable: float = 60.0
    rate_limited: float = 60.0
    ready: float = 15.0
    open: float = 15.0
    ping_interval: float = 20.0
    ping_timeout: float = 20.0
    call: float = 60.0
    frame_window: float = 10.0
    max_frames: int = 120
    rows_per_hour: int = 600
    bad_rows_per_hour: int = 50
    drain: float = 10.0


class Ended(Exception):
    def __init__(self, code: int, note: str = "", uptime: float = 0.0):
        super().__init__(code)
        self.code = code
        self.note = note or CLOSE_NOTES.get(code, f"Volrix closed the connection ({code})")
        self.uptime = uptime


SAFE_PATH = "/%:@!$&'()*+,;=-._~"
SAFE_QUERY = SAFE_PATH + "?"


def _bad_character(text: str) -> bool:
    return "\\" in text or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in text)


def trusted_setup_url(raw: Any, allowed: list[str]) -> str | None:
    if not isinstance(raw, str) or not raw or len(raw) > 500 or _bad_character(raw):
        return None
    try:
        url = urlsplit(raw)
        port = url.port
    except ValueError:
        return None
    host = (url.hostname or "").lower()
    if not host or "@" in url.netloc or ":" in host:
        return None
    for base in allowed:
        try:
            known = urlsplit(base)
            known_port = known.port
        except ValueError:
            continue
        schemes = ("https", "http") if known.scheme == "http" else ("https",)
        if url.scheme in schemes and host == (known.hostname or "").lower() and port == known_port:
            return urlunsplit(
                (
                    url.scheme,
                    host if port is None else f"{host}:{port}",
                    quote(url.path, safe=SAFE_PATH),
                    quote(url.query, safe=SAFE_QUERY),
                    quote(url.fragment, safe=SAFE_QUERY),
                )
            )
    return None


def setup_hosts(app: Any) -> list[str]:
    return [session.client(app).base, settings.volrix_web_url]


def _token_note(exc: VolrixError) -> str:
    return f"Volrix didn't refresh the access token (HTTP {exc.status})" if exc.status else UNREACHABLE


def _jitter(seconds: float) -> float:
    return seconds * random.uniform(0.8, 1.2)


class Link:
    def __init__(self, relay: ChatRelay, account_id: int, mode: str):
        self.relay = relay
        self.account_id = account_id
        self.mode = mode
        self.state = CONNECTING
        self.detail: str | None = None
        self.email = ""
        self.enabled: bool | None = None
        self.ws: ClientConnection | None = None
        self.stopping = False
        self.flooded = False
        self.answering = 0
        self.hello_took = "not sent"
        self.frames: deque[float] = deque()
        self.calls: set[asyncio.Task] = set()
        self.chores: set[asyncio.Task] = set()
        self.task = asyncio.create_task(self._run(), name=f"volrix-chat-{account_id}")

    def _set(self, state: str, detail: str | None = None) -> None:
        changed = state != self.state
        self.state, self.detail = state, detail
        if changed:
            log.info(
                "Volrix chat, account %s: %s%s", self.account_id, state, f" ({detail})" if detail else ""
            )

    def _chore(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self.chores.add(task)
        task.add_done_callback(self.chores.discard)

    async def _cancel_calls(self) -> None:
        tasks = [task for task in self.calls if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _cancel_chores(self) -> None:
        tasks = [task for task in self.chores if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def stop(self) -> None:
        self.stopping = True
        ws = self.ws
        if ws is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(ws.close(1000, "Turned off by the owner"), 5)
        await self._cancel_calls()
        await self._cancel_chores()
        if not self.task.done():
            self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self.task

    async def _token(self, fresh: bool) -> str:
        return await asyncio.shield(self._token_now(fresh))

    async def _token_now(self, fresh: bool) -> str:
        self.relay.client()
        async with self.relay.sessions() as db:
            return await session.access_token(self.relay.app, db, self.account_id, fresh)

    async def _run(self) -> None:
        timing = self.relay.timing
        delay = timing.first
        fresh = False
        last_401 = False
        while not self.stopping:
            try:
                access = await self._token(fresh)
            except session.NeedsReconnect:
                self._set(RECONNECT, session.RECONNECT)
                return
            except VolrixError as exc:
                self._set(OFFLINE, _token_note(exc))
                await asyncio.sleep(_jitter(delay))
                delay = min(delay * 2, timing.cap)
                continue
            fresh = False
            try:
                await self._connect(access)
                ended = Ended(1006)
            except Ended as exc:
                ended = exc
            except InvalidStatus as exc:
                status = exc.response.status_code
                code = {401: 4401, 403: 4403, 429: 4429}.get(status, 1006)
                ended = Ended(code, f"Volrix answered HTTP {status}")
            except (OSError, TimeoutError, InvalidHandshake):
                ended = Ended(1006, UNREACHABLE)
            except Exception:
                log.exception("Volrix chat, account %s: the relay failed", self.account_id)
                ended = Ended(1011, "The relay failed; see the backend log")
            if self.stopping:
                return
            if ended.uptime >= timing.stable:
                delay = timing.first
            code = ended.code
            if code == 4401:
                fresh = True
                if last_401 and ended.uptime < timing.stable:
                    self._set(OFFLINE, "Volrix refused the access token")
                    await asyncio.sleep(_jitter(delay))
                    delay = min(delay * 2, timing.cap)
                last_401 = True
                continue
            last_401 = False
            if code == 4403:
                await asyncio.shield(self._revoked())
                return
            if code == 4400:
                log.error("Volrix chat, account %s: Volrix closed with %s", self.account_id, code)
                await asyncio.shield(self._halt(STOPPED, BUG_NOTE.format(code=code)))
                return
            if code == 4408:
                log.warning(
                    "Volrix chat, account %s: Volrix closed with 4408 (no hello in time); hello %s",
                    self.account_id,
                    self.hello_took,
                )
            if code == 4409:
                await asyncio.shield(self._halt(STOPPED, REPLACED_NOTE))
                return
            if code in (4429, 1008):
                self._set(OFFLINE, FLOODED if code == 1008 else "Volrix asked to wait a minute")
                await asyncio.sleep(timing.rate_limited * random.uniform(1.0, 1.2))
                continue
            self._set(OFFLINE, ended.note)
            await asyncio.sleep(_jitter(delay))
            delay = min(delay * 2, timing.cap)

    async def _connect(self, access: str) -> None:
        timing = self.relay.timing
        client = self.relay.client()
        began = time.monotonic()
        hello = json.dumps(await asyncio.shield(self.relay.hello(self.mode)))
        build_s = time.monotonic() - began
        async with connect(
            relay_url(client.route or client.base),
            additional_headers={"Authorization": f"Bearer {access}"},
            subprotocols=[SUBPROTOCOL],
            max_size=MAX_FRAME,
            open_timeout=timing.open,
            ping_interval=timing.ping_interval,
            ping_timeout=timing.ping_timeout,
            close_timeout=5,
        ) as ws:
            self.ws = ws
            self.flooded = False
            self.frames.clear()
            try:
                await self._serve(ws, hello, build_s)
            finally:
                self.ws = None
                await self._cancel_calls()

    async def _serve(self, ws: ClientConnection, hello: str, build_s: float) -> None:
        started = None
        self.hello_took = f"built in {build_s:.1f} s, not sent"
        try:
            send_began = time.monotonic()
            await ws.send(hello)
            send_s = time.monotonic() - send_began
            self.hello_took = f"built in {build_s:.1f} s, sent in {send_s:.1f} s"
            if build_s + send_s >= HELLO_SLOW:
                log.warning("Volrix chat, account %s: slow hello, %s", self.account_id, self.hello_took)
            first = json.loads(await asyncio.wait_for(ws.recv(), self.relay.timing.ready))
            if not isinstance(first, dict) or first.get("type") != "ready":
                await ws.close(1002, "Expected ready")
                raise Ended(1002, "Volrix didn't answer the hello")
            started = time.monotonic()
            account = first.get("account") if isinstance(first.get("account"), dict) else {}
            self.email = str(account.get("email") or "")[:320]
            self.enabled = bool(first.get("chat_enabled"))
            url = trusted_setup_url(first.get("chat_setup_url"), setup_hosts(self.relay.app))
            self._set(READY if self.enabled else SETUP)
            await asyncio.shield(self._persist(self.enabled, url, True))
            async for raw in ws:
                self._frame(ws, raw)
        except ConnectionClosed:
            pass
        except (TimeoutError, ValueError) as exc:
            await ws.close(1002, "Bad ready")
            raise Ended(1006, "Volrix didn't answer the hello") from exc
        uptime = time.monotonic() - started if started is not None else 0.0
        raise Ended(1008 if self.flooded else (ws.close_code or 1006), uptime=uptime)

    def _too_many(self, ws: ClientConnection) -> bool:
        timing = self.relay.timing
        now = time.monotonic()
        self.frames.append(now)
        while self.frames and now - self.frames[0] > timing.frame_window:
            self.frames.popleft()
        if len(self.frames) <= timing.max_frames:
            return False
        if not self.flooded:
            self.flooded = True
            log.warning("Volrix chat, account %s: too many messages, closing", self.account_id)
            self._chore(ws.close(1008, "Too many messages"))
        return True

    def _frame(self, ws: ClientConnection, raw: str | bytes) -> None:
        if self.flooded or self._too_many(ws):
            return
        try:
            frame = json.loads(raw)
        except ValueError:
            self.relay.count(self.account_id, "invalid")
            return
        if not isinstance(frame, dict):
            self.relay.count(self.account_id, "invalid")
            return
        kind = frame.get("type")
        if kind == "call":
            task = asyncio.create_task(self._call(ws, frame))
            self.calls.add(task)
            task.add_done_callback(self.calls.discard)
        elif kind == "status" and "chat_enabled" in frame:
            enabled = bool(frame["chat_enabled"])
            if enabled != self.enabled:
                self.enabled = enabled
                self._set(READY if enabled else SETUP)
                self._chore(self._persist(enabled, None, False))
        else:
            self.relay.count(self.account_id, "invalid")

    async def _persist(self, enabled: bool, url: str | None, ready: bool) -> None:
        async with self.relay.sessions() as db:
            row = await queries.account_by_id(db, self.account_id)
            if row is None:
                return
            changed = row.chat_enabled != enabled or (ready and row.chat_setup_url != url)
            if changed:
                row.chat_enabled = enabled
                if ready:
                    row.chat_setup_url = url
                await db.commit()

    async def _call(self, ws: ClientConnection, frame: dict[str, Any]) -> None:
        id_ = frame.get("id")
        if not isinstance(id_, str) or not id_ or len(id_) > 64:
            self.relay.count(self.account_id, "invalid")
            return
        message = frame.get("message")
        started = time.monotonic()
        found = chat.describe(message)
        ask_id = message.get("id") if isinstance(message, dict) else None
        audited = chat.audited(found, ask_id)
        reserved = self.relay.reserve(self.account_id) if audited else None
        if audited and reserved is None:
            self._over_budget(found, ask_id)
        elif self.answering >= MAX_CALLS:
            found.reply = chat._error(ask_id, -32000, "Too many calls at once.")
            found.outcome, found.detail = "busy", "Too many calls at once."
        else:
            ready_box: list[Any] = []
            try:
                protect = chat.changes(self.relay.app, self.mode, message, ready_box)
            except Exception:
                log.exception("Volrix chat call failed")
                self._failed(found, ask_id)
                protect = None
            if protect is not None:
                prepared = ready_box[0] if ready_box else None
                self.answering += 1
                work = asyncio.create_task(chat.answer(self.relay.app, self.mode, message, prepared=prepared))
                work.add_done_callback(self._answered)
                if protect:
                    self.relay.keep(work)
                    try:
                        found = await asyncio.wait_for(asyncio.shield(work), self.relay.timing.call)
                    except TimeoutError:
                        self.relay.keep(
                            asyncio.create_task(self._finish_late(ws, id_, work, found, ask_id, started))
                        )
                        return
                    except asyncio.CancelledError:
                        self.relay.keep(
                            asyncio.create_task(self._finish_late(None, id_, work, found, ask_id, started))
                        )
                        raise
                    except Exception:
                        log.exception("Volrix chat call failed")
                        self._failed(found, ask_id)
                else:
                    try:
                        found = await asyncio.wait_for(work, self.relay.timing.call)
                    except TimeoutError:
                        text = f"The call took longer than {self.relay.timing.call:g} s and was stopped."
                        found.reply = chat._error(ask_id, -32000, text)
                        found.outcome, found.detail = "timeout", text
                    except asyncio.CancelledError:
                        found.outcome, found.detail = (
                            "cancelled",
                            "The connection closed before the call finished.",
                        )
                        await asyncio.shield(self._record(found, ask_id, started))
                        raise
                    except Exception:
                        log.exception("Volrix chat call failed")
                        self._failed(found, ask_id)
        if audited and found.outcome != "over_budget" and found.outcome in chat.BAD_OUTCOMES:
            if not self.relay.reserve_bad(self.account_id):
                self.relay.release(self.account_id, reserved)
                self._over_budget(found, ask_id)
        try:
            await self._deliver(ws, id_, found)
        finally:
            await asyncio.shield(self._record(found, ask_id, started))

    def _answered(self, _task: asyncio.Task) -> None:
        self.answering -= 1

    def _over_budget(self, found: chat.Answer, ask_id: Any) -> None:
        found.reply = chat._error(ask_id, -32000, "Too many calls this hour. Try again later.")
        found.outcome, found.detail = "over_budget", "Too many calls this hour."

    def _failed(self, found: chat.Answer, ask_id: Any) -> None:
        found.reply = chat._error(ask_id, -32603, "Internal error.")
        found.outcome, found.detail = "error", "Internal error."

    async def _deliver(self, ws: ClientConnection | None, id_: str, found: chat.Answer) -> None:
        if found.reply is None:
            return
        text = json.dumps(
            {"type": "result", "id": id_, "message": found.reply}, default=str, ensure_ascii=False
        )
        if len(text.encode()) > MAX_FRAME:
            small = chat._error(found.reply.get("id"), -32000, TOO_LARGE)
            text = json.dumps({"type": "result", "id": id_, "message": small})
            found.outcome, found.detail = "too_large", TOO_LARGE
        if ws is not None:
            with contextlib.suppress(ConnectionClosed):
                await ws.send(text)

    async def _finish_late(
        self,
        ws: ClientConnection | None,
        id_: str,
        work: asyncio.Task,
        found: chat.Answer,
        ask_id: Any,
        started: float,
    ) -> None:
        try:
            found = await work
        except Exception:
            log.exception("Volrix chat call failed")
            self._failed(found, ask_id)
        found.detail = (found.detail + " " if found.detail else "") + "Finished after Volrix stopped waiting."
        await self._deliver(ws if ws is not None and self.ws is ws else None, id_, found)
        await self._record(found, ask_id, started)

    async def _record(self, found: chat.Answer, ask_id: Any, started: float) -> None:
        if chat.audited(found, ask_id) and found.outcome != "over_budget":
            await self.relay.audit(self, found, int((time.monotonic() - started) * 1000))
        else:
            key = found.tool if found.method == "tools/call" and found.tool in COUNTED else found.method
            self.relay.count(self.account_id, key if key in COUNTED else found.outcome)

    async def _revoked(self) -> None:
        session.tokens(self.relay.app).pop(self.account_id, None)
        async with self.relay.sessions() as db:
            row = await queries.account_by_id(db, self.account_id)
            if row is not None:
                row.last_error = session.RECONNECT
                await db.commit()
        self._set(RECONNECT, session.RECONNECT)

    async def _halt(self, state: str, note: str) -> None:
        self._set(state, note)
        async with self.relay.sessions() as db:
            row = await queries.account_by_id(db, self.account_id)
            if row is not None:
                row.chat_stop, row.chat_note = state, note[:500]
                await db.commit()


class ChatRelay:
    def __init__(self, app: Any, sessions: Any = SessionLocal, version: str = "0.1.1"):
        self.app = app
        self.sessions = sessions
        self.version = version
        self.timing = Timing()
        self.links: dict[int, Link] = {}
        self.audits = 0
        self.counts: dict[int, Counter[str]] = {}
        self.rows: dict[int, deque[float]] = {}
        self.bad_rows: dict[int, deque[float]] = {}
        self.detached: set[asyncio.Task] = set()
        self.clients: set[Any] = set()
        self.lock = asyncio.Lock()

    def client(self) -> Any:
        found = session.client(self.app)
        self.clients.add(found)
        return found

    def keep(self, task: asyncio.Task) -> None:
        self.detached.add(task)
        task.add_done_callback(self.detached.discard)

    def _take(self, store: dict[int, deque[float]], account_id: int, limit: int) -> float | None:
        now = time.monotonic()
        used = store.setdefault(account_id, deque())
        while used and now - used[0] > 3600:
            used.popleft()
        if len(used) >= limit:
            return None
        used.append(now)
        return now

    def reserve(self, account_id: int) -> float | None:
        return self._take(self.rows, account_id, self.timing.rows_per_hour)

    def release(self, account_id: int, stamp: float | None) -> None:
        if stamp is None:
            return
        used = self.rows.get(account_id)
        if not used:
            return
        for index in range(len(used) - 1, -1, -1):
            if used[index] == stamp:
                del used[index]
                return

    def reserve_bad(self, account_id: int) -> bool:
        return self._take(self.bad_rows, account_id, self.timing.bad_rows_per_hour) is not None

    def count(self, account_id: int, key: str) -> None:
        self.counts.setdefault(account_id, Counter())[key or "invalid"] += 1

    def counted(self, account_id: int | None = None) -> dict[str, int]:
        total: Counter[str] = Counter()
        for owner, found in self.counts.items():
            if account_id is None or owner == account_id:
                total.update(found)
        return dict(total)

    async def start(self) -> None:
        async with self.sessions() as db:
            rows = await queries.accounts_with_chat_on(db, OFF, STOPPED, OLD_HELLO_STOP)
            old = [row for row in rows if row.chat_stop is not None]
            for row in old:
                log.info("Volrix chat, account %s: clearing a stop left by a slow hello (4408)", row.id)
                row.chat_stop = row.chat_note = None
            if old:
                await db.commit()
            wanted = [(row.id, row.chat_mode) for row in rows if row.chat_mode in chat.MODES]
        async with self.lock:
            for account_id, mode in wanted:
                if account_id not in self.links:
                    self.links[account_id] = Link(self, account_id, mode)

    async def apply(self, row: VolrixAccount) -> None:
        runnable = row.chat_mode in ("read", "act") and row.chat_stop is None and row.last_error is None
        async with self.lock:
            await self._stop(row.id)
            if runnable:
                self.links[row.id] = Link(self, row.id, row.chat_mode)

    async def stop(self, account_id: int) -> None:
        async with self.lock:
            await self._stop(account_id)

    async def _stop(self, account_id: int) -> None:
        link = self.links.pop(account_id, None)
        if link is not None:
            await link.stop()

    async def close(self) -> None:
        async with self.lock:
            await asyncio.gather(*(self._stop(account_id) for account_id in list(self.links)))
        if self.detached:
            await asyncio.wait(set(self.detached), timeout=self.timing.drain)
        seen: set[Any] = set()
        while True:
            current = getattr(self.app.state, "volrix", None)
            if current is not None:
                self.clients.add(current)
            pending = [client for client in self.clients if client not in seen]
            self.clients.clear()
            if not pending:
                break
            for client in pending:
                seen.add(client)
                if hasattr(client, "aclose"):
                    with contextlib.suppress(Exception):
                        await client.aclose()

    async def hello(self, mode: str) -> dict[str, Any]:
        async with self.sessions() as db:
            found = await session.registration(self.app, db)
            await db.rollback()
        name = str((found or {}).get("instance_name") or "Volrix Trade")
        built = await asyncio.to_thread(chat.catalog, self.app, mode)
        return {
            "type": "hello",
            "mode": mode,
            "software_version": self.version,
            "instance_name": name,
            "catalog_version": built.version,
        }

    def view(self, row: VolrixAccount) -> dict[str, Any]:
        mode = row.chat_mode if row.chat_mode in chat.MODES else OFF
        link = self.links.get(row.id)
        if mode == OFF:
            state, detail = OFF, None
        elif row.last_error:
            state, detail = RECONNECT, row.last_error
        elif link is not None:
            state, detail = link.state, link.detail
        elif row.chat_stop:
            state, detail = row.chat_stop, row.chat_note
        else:
            state, detail = CONNECTING, None
        return {
            "mode": mode,
            "status": state,
            "detail": detail,
            "setup_url": trusted_setup_url(row.chat_setup_url, setup_hosts(self.app))
            if state == SETUP
            else None,
        }

    async def audit(self, link: Link, found: chat.Answer, duration_ms: int) -> None:
        try:
            async with self.sessions() as db:
                row = await queries.account_by_id(db, link.account_id)
                email = link.email or (row.email if row is not None else "")
                entry = VolrixChatAction(
                    at=utcnow(),
                    account_id=link.account_id if row is not None else None,
                    email=email[:320],
                    mode=link.mode,
                    method=found.method[:64],
                    tool=found.tool[:100],
                    summary=found.summary[:300],
                    outcome=found.outcome[:16],
                    detail=found.detail[:300],
                    duration_ms=duration_ms,
                )
                queries.add_chat_action(db, entry)
                await db.flush()
                self.audits += 1
                if self.audits % PRUNE_EVERY == 0:
                    await queries.delete_chat_actions_before(
                        db, entry.id - KEEP_ACTIONS, utcnow() - timedelta(days=KEEP_DAYS)
                    )
                await db.commit()
        except Exception:
            log.exception("Couldn't record a Volrix chat call")


def relay_of(app: Any) -> ChatRelay:
    found = getattr(app.state, "chat_relay", None)
    if found is None:
        found = app.state.chat_relay = ChatRelay(app, version=getattr(app, "version", "0.1.1"))
    return found
