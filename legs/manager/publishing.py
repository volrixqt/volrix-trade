from __future__ import annotations

import uuid
from typing import Any

from core.messaging.messaging import LEG_EVENT, ORDER_INTENT, UPDATES_NEW

from ..config.manager import ALERT_COOLDOWN, CATEGORY
from ..models.leg import Leg
from ..models.states import OPEN_STATES, WT
from ..models.values import iso_ms

INTENT_PREFIX = ORDER_INTENT.split("{")[0]


class PublishingMixin:
    def status(self) -> dict[str, Any]:
        legs = list(self.legs.values())
        return {
            "ok": True,
            "legs": len(legs),
            "open": sum(1 for leg in legs if leg.state in OPEN_STATES),
            "waiting": sum(1 for leg in legs if leg.state == WT),
            "attention": sum(1 for leg in legs if leg.attention),
            "ticks": self.ticks,
            "last_tick_ms": self.last_tick_ms,
            "started_at": self.started_at,
        }

    def snapshot(self, leg: Leg) -> dict[str, Any]:
        now = self.clock()
        out = leg.snapshot(
            self.prices.get(leg.instrument), {a.account_id: self._stops_on(leg, now, a) for a in leg.accounts}
        )
        mark = self.open_marks.get(leg.instrument)
        if mark is not None:
            out["mark"] = mark[0]
        return out

    def _render(self, value: Any) -> Any:
        if isinstance(value, Leg):
            return self.snapshot(value)
        if isinstance(value, dict):
            return {k: self._render(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._render(v) for v in value]
        return value

    def _emit(self, leg: Leg, kind: str, message: str) -> None:
        if self.entering is not None and leg.uid in self.entering:
            self.held.append((leg, kind, message))
            return
        now = self.clock()
        leg.version += 1
        leg.updated_ms = now
        leg.updated_at = iso_ms(now)
        leg.trail_due = False
        leg.quiet_note = None
        self.deferred.append((leg, kind, message, leg.version, leg.updated_at))

    def _publish_deferred(self) -> None:
        while self.deferred:
            events, self.deferred = self.deferred, []
            for leg, kind, message, version, at in events:
                snapshot = self.snapshot(leg)
                snapshot["version"] = version
                snapshot["updated_at"] = at
                payload = {"type": "leg", "kind": kind, "message": message, "at": at, "leg": snapshot}
                self.publish(LEG_EVENT.format(strategy_id=leg.strategy_id), payload, f"lg:{leg.uid}:{version}")

    def _alert(self, leg: Leg, level: str, key: str, title: str, message: str, account_id: int | None = None):
        if key in leg.alerts:
            return
        leg.alerts.add(key)
        payload = {
            "level": level,
            "category": CATEGORY,
            "title": title[:200],
            "message": message,
            "dedupe_key": f"leg:{leg.uid}:{key}",
            "cooldown": ALERT_COOLDOWN,
            "at": iso_ms(self.clock()),
        }
        if account_id is not None:
            payload["account_id"] = account_id
        self.publish(UPDATES_NEW, payload, f"u:{uuid.uuid4().hex}")

    def _after(self) -> None:
        self._send_out()
        self.entering = None
        if self.held:
            held, self.held = self.held, []
            for leg, kind, message in held:
                self._emit(leg, kind, message)
        self._publish_deferred()

    def _send_out(self) -> None:
        while self.account_stops:
            self._stop_account(*self.account_stops.pop(0))
        if self.outbox:
            commands, self.outbox = self.outbox, []
            for subject, payload, msg_id in commands:
                if subject.startswith(INTENT_PREFIX):
                    self.intents += 1
                self.publish(subject, payload, msg_id)
