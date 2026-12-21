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

VERSION = os.environ.get("VOLRIX_MANAGED_VERSION")
STATUS = Path("/run/release/status/state.json")
INBOX = Path("/run/release/inbox")
BUSY = ("verifying", "switching", "recovering")


def snapshot():
    if not VERSION:
        return {"managed": False}
    try:
        state = json.loads(STATUS.read_bytes())
        state["online"] = state.get("phase") != "paused" and abs(time.time() - state["updated"]) < 90
    except (OSError, ValueError, KeyError, TypeError):
        state = {"online": False}
    return {**state, "managed": True, "current": VERSION}


def send(name: str, message: dict):
    temp = INBOX / (name + ".tmp")
    temp.write_text(json.dumps(message))
    temp.replace(INBOX / name)


async def read_software():
    return snapshot()


async def change_software(body: SoftwareAction):
    state = snapshot()
    if not state.get("online") or state.get("phase") in (*BUSY, "downloading", "checking"):
        raise HTTPException(409, "Wait for the local updater to become available.")
    if body.action in ("download", "install") and (not body.version or body.version != state.get("latest")):
        raise HTTPException(409, "Refresh the release information first.")
    if body.action == "install" and not state.get("ready"):
        raise HTTPException(409, "Download the release first.")
    if (INBOX / "request").exists():
        raise HTTPException(409, "An update request is already pending.")
    send("request", {**body.model_dump(), "id": state["id"], "at": time.time()})
    return {"queued": True}


async def blockers(app: FastAPI, automatic: bool) -> str:
    async with SessionLocal() as db:
        strategy, leg, order, test, live = await activity(db)
        if strategy or leg:
            return "A strategy is active, scheduled or needs attention. Review strategies and legs."
        if order or test:
            return "Resolve all pending orders before updating."
        if automatic and live:
            return "Broker accounts require an owner-approved update."
        accounts = await book._all(db)
        await db.commit()
        if not accounts:
            return "Complete workspace setup before updating."
        request = Request({"type": "http", "app": app, "headers": [], "method": "GET"})
        results = await asyncio.gather(
            *(
                book._ask(request, kind, account, 0)
                for account in accounts
                for kind in ("positions", "orders")
            )
        )
        for record, _ in results:
            if (
                record.state != "ok"
                or not record.fetched_at
                or abs((utcnow() - record.fetched_at).total_seconds()) > 40
            ):
                return "Sign in to every account and verify broker connectivity."
            if any(row.net_qty for row in getattr(record, "positions", ())):
                return "An account has an open position."
            if any(row.status == "PENDING" or row.pending_qty > 0 for row in getattr(record, "orders", ())):
                return "A broker still has pending orders."
        reports = await reconcile.reconcile_all(request, db, day=None, max_age_ms=40000)
        if len(reports) != len(accounts) or any(
            r.state != "ok" or not r.positions_compared or r.problems for r in reports
        ):
            return "Check broker reconciliation before updating."
    async with SessionLocal() as db:
        final = await activity(db)
        if any(final[:4]) or (automatic and final[4]):
            return "Trading activity changed during the check. Try again later."
    return ""


async def watch(app: FastAPI):
    handled = None
    while True:
        await asyncio.sleep(1)
        state = snapshot()
        key = state.get("id")
        if not state.get("online") or state.get("phase") != "verifying" or not key or key == handled:
            continue
        handled = key
        try:
            error = await asyncio.wait_for(blockers(app, state["automatic"]), 50)
        except Exception:
            error = "Trading status could not be verified. No services were restarted."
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
