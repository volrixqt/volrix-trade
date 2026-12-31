import asyncio
import json
import os
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request

from ...database.session import SessionLocal, utcnow
from ...database.software import activity
from ...schemas.software import SoftwareAction
from ..trading import book, reconcile
from .releases import CURRENT, releases

VERSION = os.environ.get("VOLRIX_MANAGED_VERSION")
STATUS = Path("/run/release/status/state.json")
INBOX = Path("/run/release/inbox")
AUTOMATIC = "Updates are installed only when you ask. Select Update now to install it."
BUSY = ("verifying", "switching", "recovering")
# The warnings the owner saw when they asked for the update that is under way.
accepted: set[str] = set()


def snapshot():
    try:
        state = json.loads(STATUS.read_bytes())
        state["online"] = state.get("phase") != "paused" and abs(time.time() - state["updated"]) < 90
    except (OSError, ValueError, KeyError, TypeError):
        state = {"online": False}
    if not VERSION and not state["online"]:
        return {"managed": False}
    return {**state, "managed": True, "source": not VERSION, "current": VERSION or CURRENT}


def send(name: str, message: dict):
    temp = INBOX / (name + ".tmp")
    temp.write_text(json.dumps(message))
    temp.replace(INBOX / name)


async def read_software():
    state = snapshot()
    return state if state["managed"] else releases.read()


async def change_software(body: SoftwareAction):
    state = snapshot()
    if not state["managed"] and body.action == "check":
        releases.check()
        return {"queued": True}
    if state.get("source") and body.action == "settings":
        raise HTTPException(409, "This install updates only when you ask it to.")
    if not state.get("online") or state.get("phase") in (*BUSY, "downloading", "checking"):
        raise HTTPException(409, "Wait for the local updater to become available.")
    if body.action in ("download", "install") and (not body.version or body.version != state.get("latest")):
        raise HTTPException(409, "Refresh the release information first.")
    if body.action == "install" and not state.get("ready"):
        raise HTTPException(409, "Download the release first.")
    if (INBOX / "request").exists():
        raise HTTPException(409, "An update request is already pending.")
    accepted.clear()
    accepted.update(body.accepted)
    # Managers up to v0.1.1 expect an hour with every change of settings.
    request = {**body.model_dump(exclude={"accepted"}), "hour": 3}
    send("request", {**request, "id": state["id"], "at": time.time()})
    return {"queued": True}


def named(text: str, accounts) -> list[str]:
    return [f"{text}: {', '.join(account.label for account in accounts)}."] if accounts else []


async def check_accounts(app: FastAPI) -> list[str]:
    async with SessionLocal() as db:
        accounts = await book._all(db)
        await db.commit()
        request = Request({"type": "http", "app": app, "headers": [], "method": "GET"})
        asks = [(account, kind) for account in accounts for kind in ("positions", "orders")]
        results = await asyncio.gather(*(book._ask(request, kind, account, 0) for account, kind in asks))
        found: dict[int, list] = {}
        for (account, _), (record, _) in zip(asks, results, strict=True):
            found.setdefault(account.id, []).append(record)
        reports = {r.account_id: r for r in await reconcile.reconcile_all(request, db, None, 40000)}
    signed_out, silent, positions, orders, mismatched = [], [], [], [], []
    for account in accounts:
        records, report = found[account.id], reports.get(account.id)
        if any(record.state in ("logged_out", "expired") for record in records):
            signed_out.append(account)
            continue
        if any(
            record.state != "ok"
            or not record.fetched_at
            or abs((utcnow() - record.fetched_at).total_seconds()) > 40
            for record in records
        ):
            silent.append(account)
            continue
        if any(row.net_qty for record in records for row in getattr(record, "positions", ())):
            positions.append(account)
        if any(
            row.status == "PENDING" or row.pending_qty > 0
            for record in records
            for row in getattr(record, "orders", ())
        ):
            orders.append(account)
        if not report or report.state != "ok" or not report.positions_compared or report.problems:
            mismatched.append(account)
    return [
        *named("Open positions", positions),
        *named("Orders still pending at the broker", orders),
        *named("Volrix's records don't match the broker", mismatched),
        *named("Not answering, so not checked", silent),
        *named("Not signed in, so not checked", signed_out),
    ]


async def concerns(app: FastAPI) -> list[str]:
    """What the owner should know before Volrix restarts. None of it stops an update they confirm."""
    try:
        accounts = await asyncio.wait_for(check_accounts(app), 40)
    except Exception:
        accounts = ["Volrix couldn't check your broker accounts."]
    try:
        # Last, as it changes the fastest.
        async with SessionLocal() as db:
            strategy, leg, order, test = await activity(db)
    except Exception:
        return ["Volrix couldn't check your strategies and orders.", *accounts]
    found = []
    if strategy:
        found.append("A strategy is running, scheduled or needs attention.")
    if leg:
        found.append("Volrix is managing an open leg, or one needs attention.")
    if order or test:
        found.append("An order placed by Volrix isn't finished.")
    return found + accounts


async def watch(app: FastAPI):
    handled = None
    while True:
        await asyncio.sleep(1)
        state = snapshot()
        key = state.get("id")
        if not state.get("online") or state.get("phase") != "verifying" or not key or key == handled:
            continue
        handled = key
        # A manager up to v0.1.1 may still be set to install by itself.
        error = AUTOMATIC if state.get("automatic") else ""
        if not error and (new := [text for text in await concerns(app) if text not in accepted]):
            error = "Nothing was changed. Select Update now again to review this first. " + new[0]
        if snapshot().get("id") != key:
            continue
        if not error and app.state.software_writes:
            error = "Workspace changes are still in progress."
        if not error:
            app.state.upgrade_until = time.monotonic() + 90
        try:
            send("approval", {"id": key, "error": error, "at": time.time()})
        except OSError:
            app.state.upgrade_until = 0
        while app.state.upgrade_until > time.monotonic():
            await asyncio.sleep(1)
            if snapshot().get("phase") not in BUSY:
                app.state.upgrade_until = 0
