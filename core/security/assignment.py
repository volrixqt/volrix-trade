from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from core.messaging.messaging import STRATEGY_ASSIGNMENT, decode, encode
from core.security import signing
from core.security.keys import MissingKey, derive

log = logging.getLogger("volrix.assignment")

PURPOSE = "strategy-assignment"
STRATEGY_OPS = frozenset(
    {
        "ping",
        "sync",
        "add",
        "add_many",
        "exit",
        "partial_exit",
        "modify",
        "trail_ref",
        "set_risk",
        "stop_reentry",
        "end",
        "squareoff",
        "archive",
        "stops",
    }
)
LEG_OPS = frozenset({"exit", "partial_exit", "modify", "trail_ref", "set_risk", "stop_reentry", "end"})
FRESH = 60.0
STALE = 180.0
ASK_TIMEOUT = 3.0
ASK_TRIES = 3


def canonical(body: dict[str, Any]) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()


def body_mac(body: dict[str, Any]) -> str:
    return hmac.new(derive(PURPOSE), canonical(body), hashlib.sha256).hexdigest()


def signed_reply(strategy_id: Any, nonce: Any, accounts: list[dict[str, Any]], mode: str, running: bool) -> dict:
    body = {
        "strategy_id": str(strategy_id),
        "nonce": str(nonce or ""),
        "accounts": accounts,
        "mode": mode,
        "running": bool(running),
    }
    return {"ok": True, **body, "sig": body_mac(body)}


@dataclass(frozen=True)
class Assignment:
    strategy_id: str
    accounts: dict[int, dict[str, Any]]
    mode: str
    running: bool


def read_reply(data: dict[str, Any], strategy_id: str, nonce: str) -> Assignment | None:
    if not data.get("ok"):
        return None
    body = {key: data.get(key) for key in ("strategy_id", "nonce", "accounts", "mode", "running")}
    if body["strategy_id"] != strategy_id or body["nonce"] != nonce:
        return None
    try:
        expected = body_mac(body)
    except MissingKey:
        return None
    if not hmac.compare_digest(expected, str(data.get("sig") or "")):
        return None
    accounts: dict[int, dict[str, Any]] = {}
    for item in body["accounts"] or []:
        try:
            accounts[int(item["account_id"])] = {
                "multiplier": max(1, int(item.get("multiplier") or 1)),
                "leverage": item.get("leverage"),
            }
        except (KeyError, TypeError, ValueError):
            continue
    mode = body["mode"] if body["mode"] in ("paper", "live") else "paper"
    return Assignment(strategy_id, accounts, mode, bool(body["running"]))


class LegsGuard:
    def __init__(
        self,
        nc: Any,
        lookup: Callable[[str], Any],
        *,
        fresh: float = FRESH,
        stale: float = STALE,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.nc = nc
        self.lookup = lookup
        self.fresh = fresh
        self.stale = stale
        self.clock = clock
        self.cache: dict[str, tuple[float, Assignment]] = {}
        self.refreshing: dict[str, asyncio.Task] = {}
        self.changes: dict[str, int] = {}
        self.epoch = 0

    def changed(self, strategy_id: str | None = None) -> None:
        if strategy_id is None:
            self.epoch += 1
            self.cache.clear()
            return
        self.changes[strategy_id] = self.changes.get(strategy_id, 0) + 1
        self.cache.pop(strategy_id, None)

    async def on_changed(self, message: Any) -> None:
        if not signing.accepted(message, signing.MAX_AGE, "account list change"):
            log.warning("Ignored an unsigned account list change on %s", getattr(message, "subject", "?"))
            return
        found = decode(message.data).get("strategy_id")
        self.changed(str(found) if found not in (None, "") else None)

    async def ask(self, strategy_id: str) -> Assignment | None:
        for _ in range(ASK_TRIES):
            nonce = secrets.token_urlsafe(18)
            mark = (self.epoch, self.changes.get(strategy_id, 0))
            try:
                reply = await signing.request(
                    self.nc,
                    STRATEGY_ASSIGNMENT,
                    encode({"strategy_id": strategy_id, "nonce": nonce}),
                    wait=ASK_TIMEOUT,
                    what="account list",
                )
            except Exception as exc:
                log.warning(
                    "The backend didn't confirm strategy %s's accounts (%s)", strategy_id, type(exc).__name__
                )
                return None
            found = read_reply(decode(reply.data), strategy_id, nonce)
            if found is None:
                log.warning("Ignored an unverifiable account list for strategy %s", strategy_id)
                return None
            if mark == (self.epoch, self.changes.get(strategy_id, 0)):
                self.cache[strategy_id] = (self.clock(), found)
                return found
        log.warning("Strategy %s's accounts kept changing while the leg handler asked for them", strategy_id)
        return None

    async def assignment(self, strategy_id: str) -> Assignment | None:
        cached = self.cache.get(strategy_id)
        if cached is not None and self.clock() - cached[0] < self.fresh:
            return cached[1]
        found = await asyncio.shield(self._asking(strategy_id))
        if found is not None:
            return found
        cached = self.cache.get(strategy_id)
        if cached is not None and self.clock() - cached[0] < self.stale:
            return cached[1]
        return None

    def _asking(self, strategy_id: str) -> asyncio.Task:
        task = self.refreshing.get(strategy_id)
        if task is not None and not task.done():
            return task
        task = asyncio.get_running_loop().create_task(self.ask(strategy_id))
        self.refreshing[strategy_id] = task

        def done(finished: asyncio.Task) -> None:
            if self.refreshing.get(strategy_id) is finished:
                del self.refreshing[strategy_id]

        task.add_done_callback(done)
        return task

    def forget_all(self) -> None:
        self.cache.clear()

    def refresh_soon(self, strategy_id: str) -> None:
        cached = self.cache.get(strategy_id)
        if cached is not None and self.clock() - cached[0] < self.fresh / 2:
            return
        self._asking(strategy_id)

    async def check(self, message: Any, request: dict[str, Any]) -> str | None:
        op = str(request.get("op") or "")
        if op == "reenter":
            if not signing.verified(message, signing.MAX_AGE):
                return f"Only Volrix services can ask the leg handler for {op}."
            return await self.limit_reentry(request)
        if signing.verified(message, signing.MAX_AGE):
            return None
        if op not in STRATEGY_OPS:
            return f"Only Volrix services can ask the leg handler for {op or 'this'}."
        if op == "ping":
            return None
        owner = str(request.get("strategy_id") or "")
        leg = request.get("leg")
        if op == "add":
            if not isinstance(leg, dict):
                return None
            leg_owner = str(leg.get("strategy_id") or "")
            owner = owner or leg_owner
            if leg_owner != owner:
                return "A strategy can only add legs to itself."
        if not owner:
            return "Say which strategy is asking (strategy_id)."
        if op in LEG_OPS:
            existing = self.lookup(str(request.get("uid") or ""))
            if existing is not None and str(getattr(existing, "strategy_id", "")) != owner:
                return "That leg belongs to another strategy."
        if op == "sync":
            self.refresh_soon(owner)
            return None
        if op == "add":
            return await self.limit_accounts(owner, leg)
        if op == "add_many":
            return (await self.check_many(message, request))[0]
        return None

    async def limit_reentry(self, request: dict[str, Any]) -> str | None:
        leg = self.lookup(str(request.get("uid") or ""))
        if leg is None:
            return None
        found = await self.assignment(str(getattr(leg, "strategy_id", "") or ""))
        if found is None:
            return "The leg handler couldn't confirm this strategy's accounts with the backend; try again."
        listed = (getattr(leg, "execution", None) or {}).get("accounts") or []
        allowed = [
            item["account_id"]
            for item in listed
            if isinstance(item, dict) and item.get("account_id") in found.accounts
        ]
        if not allowed:
            return "None of this leg's accounts is still enabled for the strategy, so it can't be re-entered."
        request["accounts"] = allowed
        return None

    async def check_many(self, message: Any, request: dict[str, Any]) -> tuple[str | None, list[str | None]]:
        legs = request.get("legs")
        legs = legs if isinstance(legs, list) else []
        if signing.verified(message, signing.MAX_AGE):
            return None, [None] * len(legs)
        owner = str(request.get("strategy_id") or "")
        if not owner:
            return "Say which strategy is asking (strategy_id).", []
        if any(isinstance(leg, dict) and str(leg.get("strategy_id") or owner) != owner for leg in legs):
            return "A strategy can only add legs to itself.", []
        if not any(isinstance(leg, dict) and isinstance(leg.get("execution"), dict) for leg in legs):
            return None, [None] * len(legs)
        found = await self.assignment(owner)
        problem = self.confirmed(found)
        if problem is not None:
            return problem, []
        return None, [
            self.allowed(found, leg) if isinstance(leg, dict) and isinstance(leg.get("execution"), dict) else None
            for leg in legs
        ]

    async def limit_accounts(self, owner: str, leg: dict[str, Any]) -> str | None:
        execution = leg.get("execution")
        if not isinstance(execution, dict):
            return None
        found = await self.assignment(owner)
        problem = self.confirmed(found)
        if problem is not None:
            return problem
        return self.allowed(found, leg)

    @staticmethod
    def confirmed(found: Assignment | None) -> str | None:
        if found is None:
            return "The leg handler couldn't confirm this strategy's accounts with the backend; try again."
        if not found.running:
            return "This strategy isn't running, so it can't add legs."
        return None

    @staticmethod
    def allowed(found: Assignment, leg: dict[str, Any]) -> str | None:
        execution = leg["execution"]
        wanted = execution.get("accounts")
        allowed = []
        for item in wanted if isinstance(wanted, list) else []:
            if not isinstance(item, dict):
                continue
            try:
                account_id = int(item.get("account_id"))
            except (TypeError, ValueError):
                continue
            link = found.accounts.get(account_id)
            if link is None:
                continue
            entry = {key: value for key, value in item.items() if key != "leverage"}
            entry.update(account_id=account_id, multiplier=link["multiplier"])
            if link["leverage"]:
                entry["leverage"] = link["leverage"]
            allowed.append(entry)
        if not allowed:
            return "None of these accounts is linked to this strategy, so the leg wasn't added."
        execution["accounts"] = allowed
        execution["mode"] = found.mode
        return None
