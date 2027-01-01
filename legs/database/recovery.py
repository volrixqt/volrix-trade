from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from core.messaging.messaging import UPDATES_NEW
from core.security.text import clean

from ..config.manager import CATEGORY
from ..config.nats import BACKEND_WAIT, HELD_KEEP_DAYS
from ..models.limit import LIMIT_PREFIX
from ..nats.requests import _open_legs
from .state import UNSIGNED, Doubt

log = logging.getLogger("volrix.legs")

HELD_ALERT_COOLDOWN = 6 * 3600
NAMED = 10


def merge_snapshots(stored: dict[str, dict[str, Any]], backend: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged = dict(stored)
    for snapshot in backend:
        uid = snapshot.get("uid")
        if not uid:
            continue
        mine = merged.get(uid)
        if mine is None or int(snapshot.get("version") or 0) > int(mine.get("version") or 0):
            merged[uid] = snapshot
    return list(merged.values())


def names(uids: list[str]) -> str:
    shown = ", ".join(clean(uid, 40) for uid in uids[:NAMED])
    return shown if len(uids) <= NAMED else f"{shown} and {len(uids) - NAMED} more"


class StateRecoveryMixin:
    async def recover(self, stop: asyncio.Event) -> dict[str, Any] | None:
        if not await self.state.open(self.js):
            self.recovered_from = "the backend"
            return await _open_legs(self.nc, stop)
        stored = await self.state.load()
        doubtful: dict[str, Doubt] = dict(getattr(self.state, "doubtful", None) or {})
        limits = [stored.pop(uid) for uid in list(stored) if uid.startswith(LIMIT_PREFIX)]
        for uid in [uid for uid in doubtful if uid.startswith(LIMIT_PREFIX)]:
            log.warning("Ignored unverified account limits %s (%s)", clean(uid, 40), doubtful.pop(uid).reason)
        backend = await _open_legs(self.nc, stop, wait=BACKEND_WAIT)
        if backend is None and doubtful:
            log.error(
                "%d stored leg state(s) can't be verified and the backend didn't list the open legs within "
                "%.0f s; waiting for the backend before any leg is restored",
                len(doubtful),
                BACKEND_WAIT,
            )
            self.state_alert(
                "critical",
                "waiting",
                "Leg handler is waiting for the backend",
                f"{len(doubtful)} stored leg state(s) ({names(sorted(doubtful))}) aren't signed by the leg "
                "handler, so they are checked against the backend's list of open legs, and the backend "
                "hasn't answered. No leg is managed until it does: stops, targets and exits of open legs "
                "aren't running. Start the backend; nothing was traded on the unverified state.",
            )
            backend = await _open_legs(self.nc, stop)
            if backend is None:
                return None
        if backend is None:
            self.recovered_from = "the leg state store (the backend didn't answer)"
            log.warning(
                "The backend didn't list open legs within %.0f s; recovering from the state store",
                BACKEND_WAIT,
            )
            return {"legs": list(stored.values()), "orders": {}, "limit_states": limits}
        self.recovered_from = "the leg state store and the backend"
        listed = backend.get("legs") or []
        self.settle_doubtful(doubtful, {str(leg.get("uid")) for leg in listed if leg.get("uid")})
        return {
            "legs": merge_snapshots(stored, listed),
            "orders": backend.get("orders") or {},
            "limits": backend.get("limits"),
            "limit_states": limits,
        }

    def settle_doubtful(self, doubtful: dict[str, Doubt], listed: set[str]) -> None:
        replaced = sorted(uid for uid in doubtful if uid in listed)
        held = sorted(uid for uid in doubtful if uid not in listed)
        self.held = {}
        for uid in held:
            doubt = doubtful[uid]
            if self.state.expired(doubt):
                log.warning(
                    "Removed the unverified leg state %s from the store: held for more than %d days",
                    clean(uid, 40),
                    HELD_KEEP_DAYS,
                )
                self.state.drop(uid)
            else:
                self.held[uid] = doubt.reason
        if replaced:
            log.warning(
                "%d stored leg state(s) weren't signed by the leg handler; using the backend's copy: %s",
                len(replaced),
                names(replaced),
            )
        forged = [uid for uid in replaced if doubtful[uid].reason != UNSIGNED]
        if forged:
            self.state_alert(
                "critical",
                "replaced",
                "Stored leg state failed its check",
                f"{len(forged)} leg state(s) in the leg handler's store ({names(forged)}) carry a signature "
                "that doesn't match: they were changed outside the leg handler or written with another "
                "service key. The leg handler restored these legs from the backend's signed copy instead "
                "and sent no order from the stored state. Check these legs and their positions.",
            )
        if not self.held:
            return
        unsigned = sorted(uid for uid, reason in self.held.items() if reason == UNSIGNED)
        others = sorted(uid for uid in self.held if uid not in unsigned)
        log.error(
            "%d stored leg state(s) can't be verified and the backend doesn't list them; not restored: %s",
            len(self.held),
            names(sorted(self.held)),
        )
        if others:
            self.state_alert(
                "critical",
                "held",
                "Leg state not restored: it failed its check",
                f"{len(others)} leg state(s) in the leg handler's store ({names(others)}) carry a signature "
                "that doesn't match or can't be read, and the backend doesn't list these legs as open. They "
                "were changed outside the leg handler. They were not restored, no order was sent "
                "for them and nothing is managed for them. If you have positions you don't recognise, check "
                f"them at the broker. The entries stay in the store for {HELD_KEEP_DAYS} days "
                "(internal.legs.status lists them).",
            )
        if unsigned:
            self.state_alert(
                "warning",
                "unsigned",
                "Leg state not restored: written without a signature",
                f"{len(unsigned)} leg state(s) in the leg handler's store ({names(unsigned)}) have no "
                "signature (written by a version before signed leg state, or by something other than the "
                "leg handler) and the backend doesn't list these legs as open or traded today. They were "
                "not restored and no order was sent for them; legs that are open or were traded today "
                f"come from the backend. The entries stay in the store for {HELD_KEEP_DAYS} days.",
            )

    def state_alert(self, level: str, key: str, title: str, message: str) -> None:
        self.publisher(
            UPDATES_NEW,
            {
                "level": level,
                "category": CATEGORY,
                "title": title,
                "message": message,
                "dedupe_key": f"legs:state:{key}",
                "cooldown": HELD_ALERT_COOLDOWN,
            },
            f"u:{uuid.uuid4().hex}",
        )
