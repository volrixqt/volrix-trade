from __future__ import annotations

import logging
import uuid
from decimal import Decimal
from typing import Any

from core.trading.orders import Status

from ..models.orders import Child, Parent, iso, money, utcnow

log = logging.getLogger("volrix.engine")


class EventsMixin:
    def _emit_parent(self, parent: Parent) -> None:
        self.publish(
            parent.request.account_id,
            {"type": "parent", "parent": parent.snapshot()},
            f"p:{parent.intent_id}:{parent.version}",
        )

    def _emit_child(self, parent: Parent, child: Child, fill: tuple[int, Decimal] | None) -> None:
        payload: dict[str, Any] = {"type": "child", "child": child.snapshot(), "fill": None}
        if fill:
            payload["fill"] = {"quantity": fill[0], "price": money(fill[1]), "filled_after": child.filled_qty}
        self.publish(child.account_id, payload, f"c:{child.client_id}:{child.version}")

    def note(
        self,
        parent: Parent,
        message: str,
        *,
        kind: str = "note",
        child: Child | None = None,
        status: str | None = None,
        ref: str | None = None,
    ) -> None:
        log.info("%s %s: %s", parent.intent_id, child.client_id if child else "", message)
        ref = ref or uuid.uuid4().hex
        self.publish(
            parent.request.account_id,
            {
                "type": "note",
                "kind": kind,
                "ref": ref,
                "intent_id": parent.intent_id,
                "client_id": child.client_id if child else None,
                "status": status,
                "message": message,
                "at": iso(utcnow()),
            },
            f"n:{ref}",
        )

    def _update_parent(self, parent: Parent, *, force: bool = False) -> None:
        state = parent.compute()
        if force or state != parent.state:
            parent.state = state
            parent.version += 1
            parent.updated_at = utcnow()
            self._emit_parent(parent)
            if state.final:
                log.info("Order %s is %s (%s)", parent.intent_id, state.status, state.reason or "")

    def _child_changed(self, parent: Parent, child: Child, fill: tuple[int, Decimal] | None = None) -> None:
        child.version += 1
        child.updated_at = utcnow()
        self._emit_child(parent, child, fill)
        if child.status == Status.REJECTED and parent.sending and not parent.stop_reason:
            parent.stop_reason = f"Stopped sending after child {child.seq} was rejected."
        self._update_parent(parent)
