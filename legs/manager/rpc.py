from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from ..config.manager import NEW_LEG_OPS, WAIT_CANCELLED
from ..models.errors import LegError
from ..models.leg import Leg
from ..models.states import DONE, WT
from ..models.values import ms_of
from .risk import RuleInvalid

log = logging.getLogger("volrix.legs")


@dataclass(frozen=True)
class Decided:
    cmd_id: str
    op: str
    reply: dict[str, Any]
    at: int
    repeat: bool


class RpcMixin:
    def rpc(self, request: dict[str, Any], refused: list[str | None] | None = None) -> dict[str, Any]:
        return self.finish(self.decide(request, refused))

    def decide(self, request: dict[str, Any], refused: list[str | None] | None = None) -> Decided:
        now = self.clock()
        cmd_id = str(request.get("cmd_id") or "")[:128]
        if cmd_id and cmd_id in self.replies:
            return Decided(cmd_id, "", self.replies[cmd_id][1], now, True)
        op = str(request.get("op") or "")
        handler = self.ops.get(op)
        if op in NEW_LEG_OPS and self.entering is None:
            self.entering = set()
        try:
            if handler is None:
                raise LegError(f"Unknown operation {op!r}.")
            reply = handler(request, refused) if op == "add_many" else handler(request)
        except LegError as exc:
            reply = {"ok": False, "error": exc.message}
        except RuleInvalid as exc:
            reply = {"ok": False, "error": exc.message}
        except Exception as exc:
            log.exception("legs.rpc %s failed", op)
            reply = {"ok": False, "error": f"The leg handler failed on {op} ({type(exc).__name__})."}
        self._send_out()
        return Decided(cmd_id, op, reply, now, False)

    def finish(self, decided: Decided) -> dict[str, Any]:
        if decided.repeat:
            return decided.reply
        self._after()
        reply = self._render(decided.reply)
        if decided.cmd_id and decided.op not in ("ping", "sync"):
            self.replies[decided.cmd_id] = (decided.at, reply)
        return reply

    def _op_ping(self, request: dict[str, Any]) -> dict[str, Any]:
        status = self.status()
        return {"ok": True, "service": "legs", "legs": status["legs"], "open": status["open"]}

    def _op_sync(self, request: dict[str, Any]) -> dict[str, Any]:
        strategy_id = str(request.get("strategy_id") or "")
        strategy_uid = str(request.get("strategy_uid") or "")
        since_ms = ms_of(request.get("strategy_created_at"))
        best: dict[str, Leg] = {}
        foreign = 0
        for leg in self._strategy_legs(strategy_id):
            if leg.archived:
                continue
            if not self._owned(leg, strategy_uid, since_ms):
                foreign += 1
                continue
            current = best.get(leg.leg_id)
            if current is None or current.cycle < leg.cycle:
                best[leg.leg_id] = leg
        legs = sorted(best.values(), key=lambda leg: (leg.created_at or "", leg.uid))
        reply: dict[str, Any] = {"ok": True, "legs": legs, "at_ms": self.clock()}
        if foreign:
            reply["foreign"] = foreign
            if (strategy_id, strategy_uid) not in self.foreign_noted:
                self.foreign_noted.add((strategy_id, strategy_uid))
                log.warning(
                    "Strategy %s (%s) asked for its legs; %d leg(s) under that id belong to an earlier strategy "
                    "and weren't given to it",
                    strategy_id,
                    strategy_uid,
                    foreign,
                )
        return reply

    def _op_forget(self, request: dict[str, Any]) -> dict[str, Any]:
        strategy_id = str(request.get("strategy_id") or "")
        if not strategy_id:
            raise LegError("Say which strategy's legs to forget (strategy_id).")
        legs = self._strategy_legs(strategy_id)
        unfinished = [leg for leg in legs if not leg.final]
        if unfinished:
            raise LegError(
                f"Strategy {strategy_id} still has {len(unfinished)} leg(s) that aren't closed with the leg "
                "handler. Square them off first."
            )
        for leg in legs:
            self._forget_leg(leg)
        self.stop_until.pop(strategy_id, None)
        log.info("Forgot strategy %s: %d leg(s) dropped", strategy_id, len(legs))
        return {"ok": True, "count": len(legs)}

    def _op_stop_reentry(self, request: dict[str, Any]) -> dict[str, Any]:
        leg = self._leg(request)
        freeze_wait = request.get("freeze_wait", True) is not False
        cancel_wait = request.get("cancel_wait", True) is not False
        leg.reentry_frozen = True
        if freeze_wait:
            leg.wait_frozen = True
            if cancel_wait and leg.state == WT:
                self._exit(leg, reason="cancelled", remark=WAIT_CANCELLED, lead="Re-entry stopped")
                return {"ok": True, "leg": leg}
            self._reindex(leg)
        self._emit(leg, "modified", "Re-entry stopped.")
        return {"ok": True, "leg": leg}

    def _op_end(self, request: dict[str, Any]) -> dict[str, Any]:
        leg = self._leg(request)
        if leg.state != DONE:
            raise LegError(f"{leg.label} is still open; exit it instead.")
        if not leg.ended:
            leg.ended = True
            self._emit(leg, "modified", f"The strategy ended {leg.label}; it can't be re-entered.")
        return {"ok": True, "leg": leg}

    def _op_archive(self, request: dict[str, Any]) -> dict[str, Any]:
        strategy_id = str(request.get("strategy_id") or "")
        uids = request.get("uids")
        wanted = {str(u) for u in uids} if isinstance(uids, list) else None
        count = 0
        for leg in self._strategy_legs(strategy_id):
            if leg.archived or not leg.final or (wanted is not None and leg.uid not in wanted):
                continue
            leg.archived = True
            self._emit(leg, "archived", f"{leg.label} (cycle {leg.cycle}) archived.")
            count += 1
        return {"ok": True, "count": count}
