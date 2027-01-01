from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .states import SCHEDULED, STOP
from .values import as_float, iso_ms, ms_of


@dataclass
class LegOrder:
    intent_id: str
    kind: str
    side: str
    lots: int
    order_type: str
    price: float | None = None
    status: str = "PENDING"
    final: bool = False
    filled: int = 0
    average_price: float | None = None
    reason: str | None = None
    error: dict[str, Any] | None = None
    sent_at: str | None = None
    updated_at: str | None = None
    version: int = 0
    timeout_at_ms: int | None = None
    cancel: str | None = None
    reference_price: float | None = None
    cancel_sent_ms: int | None = None
    cancel_count: int = 0
    attempt: int = 1
    modifies: int = 0
    rounds: int = 0
    send_at_ms: int | None = None
    stale: bool = False
    trigger_price: float | None = None
    want_trigger: float | None = None
    want_price: float | None = None
    modify_at_ms: int | None = None
    chase_at_ms: int | None = None
    cancel_at_ms: int | None = None
    until_ms: int | None = None
    change_sends: int = 0
    placed: bool = False
    protection: float | None = None
    band: float | None = None
    chase_alerted: bool = False
    cancel_stuck: bool = False
    cut: int = 0
    hedge: tuple[str, ...] = ()
    hedge_after_ms: int | None = None
    adopted: bool = False
    resend: bool = False

    @property
    def pending(self) -> int:
        return 0 if self.final else max(self.lots - self.filled, 0)

    @property
    def scheduled(self) -> bool:
        return self.status == SCHEDULED and not self.final

    def state(self) -> tuple:
        if self.kind == STOP:
            return (
                self.status,
                self.final,
                self.filled,
                self.average_price,
                self.reason,
                self.trigger_price,
                self.price,
                self.placed,
            )
        return (self.status, self.final, self.filled, self.average_price, self.reason)

    def snapshot(self) -> dict[str, Any]:
        out = self._snapshot()
        if self.hedge and self.scheduled:
            out.update(hedge=list(self.hedge), hedge_after_ms=self.hedge_after_ms)
        if self.adopted:
            out["adopted"] = True
        if self.kind == STOP:
            out.update(
                trigger_price=self.trigger_price,
                want_trigger=self.want_trigger,
                want_price=self.want_price,
                modify_at_ms=self.modify_at_ms,
                chase_at_ms=self.chase_at_ms,
                cancel_at_ms=self.cancel_at_ms,
                until_ms=self.until_ms,
                change_sends=self.change_sends,
                placed=self.placed,
            )
        return out

    def _snapshot(self) -> dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "kind": self.kind,
            "side": self.side,
            "lots": self.lots,
            "order_type": self.order_type,
            "price": self.price,
            "status": self.status,
            "final": self.final,
            "filled": self.filled,
            "average_price": self.average_price,
            "reason": self.reason,
            "error": self.error,
            "sent_at": self.sent_at,
            "updated_at": self.updated_at,
            "version": self.version,
            "timeout_at_ms": self.timeout_at_ms,
            "cancel": self.cancel,
            "reference_price": self.reference_price,
            "cancel_sent_ms": self.cancel_sent_ms,
            "cancel_count": self.cancel_count,
            "attempt": self.attempt,
            "modifies": self.modifies,
            "rounds": self.rounds,
            "protection": self.protection,
            "band": self.band,
            "chase_alerted": self.chase_alerted,
            "cancel_stuck": self.cancel_stuck,
            "cut": self.cut,
            "send_at": iso_ms(self.send_at_ms) if self.scheduled else None,
            "send_at_ms": self.send_at_ms if self.scheduled else None,
        }

    @classmethod
    def from_snapshot(cls, data: dict[str, Any]) -> LegOrder:
        return cls(
            intent_id=str(data["intent_id"]),
            kind=str(data.get("kind") or "entry"),
            side=str(data.get("side") or "BUY"),
            lots=int(data.get("lots") or 0),
            order_type=str(data.get("order_type") or "MARKET"),
            price=as_float(data.get("price")),
            status=str(data.get("status") or "PENDING"),
            final=bool(data.get("final")),
            filled=int(data.get("filled") or 0),
            average_price=as_float(data.get("average_price")),
            reason=data.get("reason"),
            error=data.get("error") if isinstance(data.get("error"), dict) else None,
            sent_at=data.get("sent_at"),
            updated_at=data.get("updated_at"),
            version=int(data.get("version") or 0),
            timeout_at_ms=data.get("timeout_at_ms"),
            cancel=data.get("cancel"),
            reference_price=as_float(data.get("reference_price")),
            cancel_sent_ms=data.get("cancel_sent_ms"),
            cancel_count=int(data.get("cancel_count") or 0),
            attempt=int(data.get("attempt") or 1),
            modifies=int(data.get("modifies") or 0),
            rounds=int(data.get("rounds") or 0),
            protection=as_float(data.get("protection")),
            band=as_float(data.get("band")),
            chase_alerted=bool(data.get("chase_alerted")),
            cancel_stuck=bool(data.get("cancel_stuck")),
            cut=int(data.get("cut") or 0),
            send_at_ms=data.get("send_at_ms") or ms_of(data.get("send_at")),
            trigger_price=as_float(data.get("trigger_price")),
            want_trigger=as_float(data.get("want_trigger")),
            want_price=as_float(data.get("want_price")),
            modify_at_ms=data.get("modify_at_ms"),
            chase_at_ms=data.get("chase_at_ms"),
            cancel_at_ms=data.get("cancel_at_ms"),
            until_ms=data.get("until_ms"),
            change_sends=int(data.get("change_sends") or 0),
            placed=bool(data["placed"]) if "placed" in data else int(data.get("version") or 0) > 0,
            hedge=tuple(str(uid) for uid in data.get("hedge") or ()),
            hedge_after_ms=data.get("hedge_after_ms"),
            adopted=bool(data.get("adopted")),
        )
