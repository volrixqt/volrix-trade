from __future__ import annotations

import logging
from datetime import UTC, datetime

from ..config.hub import ALERT_COOLDOWN, BEHIND_ALERT_MS
from .routes import BACKUP_UNHEARD, FAILBACK, FAILOVER, MOVE, Route

log = logging.getLogger("volrix.stream.hub")


class AlertsMixin:
    def _notice(self, dedupe: str, title: str, message: str, account_id: int | None) -> None:
        now = self.mono()
        if now - self.alerted.get(dedupe, -ALERT_COOLDOWN) < ALERT_COOLDOWN:
            return
        self.alerted[dedupe] = now
        log.warning("%s: %s", title, message)
        if self.alert is None:
            return
        try:
            self.alert(
                {
                    "level": "warning",
                    "category": "streams",
                    "title": title,
                    "message": message,
                    "account_id": account_id,
                    "dedupe_key": dedupe,
                    "cooldown": ALERT_COOLDOWN,
                    "at": datetime.now(UTC).isoformat(timespec="seconds"),
                }
            )
        except Exception:
            log.exception("Couldn't queue a stream alert")

    def _label(self, account_id: int) -> str:
        account = self.plan.accounts.get(account_id) if self.plan else None
        return account.label if account else f"account #{account_id}"

    @staticmethod
    def _names(routes: list[Route]) -> str:
        return ", ".join(r.item.symbol for r in routes[:5]) + (
            f" +{len(routes) - 5}" if len(routes) > 5 else ""
        )

    def _record(self, routes: list[Route], old: int, new: int, reason: str, kind: str) -> None:
        names = self._names(routes)
        event = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "kind": kind,
            "from": old,
            "to": new,
            "from_label": self._label(old),
            "to_label": self._label(new),
            "reason": reason,
            "instruments": len(routes),
            "sample": names,
        }
        self.switches.appendleft(event)
        routine = kind == FAILBACK and reason == BACKUP_UNHEARD
        log.log(
            logging.INFO if routine else logging.WARNING,
            "%s: %d instrument(s) %s -> %s (%s)",
            kind,
            len(routes),
            old,
            new,
            reason,
        )
        if kind == FAILOVER:
            self.away.add((old, new))
        if self.alert is None or kind == MOVE or routine:
            return
        if kind == FAILBACK and (new, old) not in self.away:
            return
        dedupe = f"stream:{kind}:{old}:{new}:{reason}"
        now = self.mono()
        if now - self.alerted.get(dedupe, -ALERT_COOLDOWN) < ALERT_COOLDOWN:
            return
        self.alerted[dedupe] = now
        if kind == FAILBACK:
            self.away.discard((new, old))
        if kind == FAILOVER:
            title = f"Data stream moved to backup {event['to_label']}"
            message = (
                f"{len(routes)} instrument(s) moved from {event['from_label']} to {event['to_label']}: {reason}. "
                f"{names}."
            )
        else:
            title = f"Data stream back on {event['to_label']}"
            message = f"{len(routes)} instrument(s) moved back from {event['from_label']}: {reason}. {names}."
        try:
            self.alert(
                {
                    "level": "warning",
                    "category": "streams",
                    "title": title,
                    "message": message,
                    "account_id": old if kind == FAILOVER else new,
                    "dedupe_key": dedupe,
                    "cooldown": ALERT_COOLDOWN,
                    "at": event["at"],
                }
            )
        except Exception:
            log.exception("Couldn't queue a stream alert")

    def watch(self) -> None:
        for name, stage in self.stages().items():
            stage.check()
            lag = stage.lag_ms()
            limit = getattr(stage, "alert_ms", BEHIND_ALERT_MS)
            if lag > limit and name not in self.lagging:
                self.lagging.add(name)
                self._notice(
                    f"stream:behind:{name}",
                    f"Data stream output {name} is falling behind",
                    f"The oldest item waiting for {name} is {lag / 1000:.0f} s old ({stage.pending} {stage.unit} "
                    "queued). Nothing is dropped; if it keeps growing the stream slows its intake.",
                    None,
                )
            elif lag <= limit and name in self.lagging and not stage.behind:
                self.lagging.discard(name)
