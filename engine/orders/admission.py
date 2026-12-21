from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from brokers.shared.base import failure
from brokers.shared.orders import OrderSpec
from core.catalog.instruments import broker_mapping
from core.trading.orders import OrderInvalid, OrderRequest, plan

from ..models.access import AccountUnavailable
from ..models.orders import Parent, utcnow
from .constants import INVALID_REQUEST, STALE, UNAVAILABLE

log = logging.getLogger("volrix.engine")


def placed_at(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


def command_age(now: datetime, created: datetime | None, signed_at: float | None) -> float | None:
    ages = []
    if created is not None:
        ages.append((now - created).total_seconds())
    if signed_at is not None:
        ages.append(now.timestamp() - signed_at)
    if not ages:
        return None
    return max(ages, key=abs)


class AdmissionMixin:
    def accept(self, data: dict[str, Any], signed_at: float | None = None) -> asyncio.Task | None:
        intent_id = str(data.get("intent_id") or "")
        if intent_id in self.admitting:
            log.warning("Ignored duplicate intent %s", intent_id[:64])
            return None
        if intent_id:
            early = self.early_cancels.pop(intent_id, None) is not None
            self.admitting[intent_id] = {"cancel": early, "modify": None, "account_id": data.get("account_id")}
        return self._spawn(self._admit(intent_id, data, signed_at), f"submit {intent_id[:64]}")

    async def _admit(self, intent_id: str, data: dict[str, Any], signed_at: float | None = None) -> None:
        try:
            await self.submit(data, signed_at)
        except Exception:
            log.exception("Taking order %s failed", intent_id[:64])
            if intent_id and intent_id not in self.parents:
                try:
                    request = OrderRequest.from_dict(data)
                except OrderInvalid:
                    request = self._bare_request(data)
                except Exception:
                    return
                self._reject(
                    request, None, "Not sent: the engine failed while taking this order.", kind=UNAVAILABLE
                )
        finally:
            self.admitting.pop(intent_id, None)

    @staticmethod
    def _bare_request(data: dict[str, Any]) -> OrderRequest:
        return OrderRequest(
            intent_id=str(data.get("intent_id") or ""),
            account_id=int(data["account_id"]),
            instrument=str(data.get("instrument") or "")[:40],
            side=str(data.get("side") or "")[:8],
            quantity=0,
            order_type=str(data.get("order_type") or "")[:8],
            product=str(data.get("product") or "")[:16],
            strategy_id=data.get("strategy_id"),
        )

    async def submit(self, data: dict[str, Any], signed_at: float | None = None) -> Parent | None:
        try:
            request = OrderRequest.from_dict(data)
        except OrderInvalid as exc:
            intent_id = str(data.get("intent_id") or "")
            if exc.field in ("intent_id", "account_id"):
                log.error("Dropped an intent that can't be tracked (%s): %s", exc.message, intent_id[:64])
                return None
            return self._reject(self._bare_request(data), None, exc.message)

        existing = self.parents.get(request.intent_id)
        if existing is not None:
            log.warning("Duplicate intent %s: sent its current state again", request.intent_id)
            self._update_parent(existing, force=True)
            return existing
        if request.intent_id in self.known_intents:
            log.warning("Ignored duplicate intent %s", request.intent_id)
            return None
        self.known_intents.add(request.intent_id)

        created = placed_at(request.created_at)
        if created is None:
            return self._reject(
                request,
                None,
                "Not sent: this order doesn't say when it was placed (created_at), so the engine can't tell "
                "whether it is still wanted.",
            )
        age = command_age(utcnow(), created, signed_at)
        if self.intent_ttl and age > self.intent_ttl:
            return self._reject(
                request,
                None,
                f"Not sent: the engine received this order {int(age)} s after it was placed.",
                kind=STALE,
            )
        if self.intent_ttl and age < -self.intent_ttl:
            return self._reject(
                request,
                None,
                f"Not sent: this order is dated {int(-age)} s ahead of the engine's clock.",
                kind=STALE,
            )

        received = self.clock.now()
        late = (utcnow() - created).total_seconds()
        master = self.master()
        known = self.accounts.get(request.account_id)
        looked_up = (
            asyncio.ensure_future(master.fetch(request.instrument, known.broker if known else None))
            if master is not None
            else None
        )
        try:
            access = await self.credentials.get(request.account_id)
        except AccountUnavailable as exc:
            if looked_up is not None:
                looked_up.cancel()
            return self._reject(request, None, str(exc), kind=exc.kind)
        accessed = self.clock.now()
        if looked_up is None:
            return self._reject(
                request, access.broker, "The engine hasn't loaded the instrument lists yet.", kind=UNAVAILABLE
            )
        instrument = await looked_up
        try:
            checked = plan(request, instrument, access.broker, today=self.today())
        except OrderInvalid as exc:
            parent = self._reject(request, access.broker, exc.message, instrument=instrument)
            return parent

        parent = Parent(
            request=request,
            broker=access.broker,
            instrument_name=checked.instrument.display_name,
            broker_symbol=checked.broker_symbol,
            segment=checked.instrument.segment,
            expiry=checked.instrument.expiry,
            lot_size=checked.instrument.lot_size,
            series=checked.instrument.series,
            multiplier=checked.multiplier,
            max_child=checked.max_child,
            planned=checked.children,
            template=OrderSpec(
                client_id="",
                segment=checked.instrument.segment,
                exchange=checked.broker_exchange,
                symbol=checked.broker_symbol,
                token=checked.broker_token,
                side=request.side,
                quantity=0,
                order_type=request.order_type,
                product=request.product,
                validity=request.validity,
                price=request.price,
                trigger_price=request.trigger_price,
                after_market=request.after_market,
                tick_size=checked.instrument.tick_size,
                instrument_type=checked.instrument.instrument_type,
                reference_price=request.reference_price,
            ),
            sending=True,
            timing={"received": received, "late": late, "access": accessed - received, "ready": self.clock.now()},
        )
        self.parents[request.intent_id] = parent
        held = self.admitting.get(request.intent_id)
        if self.early_cancels.pop(request.intent_id, None) is not None:
            held = {**(held or {"modify": None}), "cancel": True}
        if held is not None and held["cancel"]:
            parent.cancel_requested = True
            parent.sending = False
            self._update_parent(parent, force=True)
            log.info("Order %s cancelled before it was sent", request.intent_id)
            return parent
        self._update_parent(parent, force=True)
        if held is not None and held["modify"] is not None:
            self._queue_modify(parent, *held["modify"])
        self._spawn(self._send(parent, access), f"send {request.intent_id}")
        return parent

    def _reject(
        self,
        request: OrderRequest,
        broker: str | None,
        reason: str,
        *,
        instrument=None,
        kind: str = INVALID_REQUEST,
    ) -> Parent:
        parent = Parent(request=request, broker=broker, stop_reason=reason, stop_error=failure(kind))
        if instrument is not None:
            parent.instrument_name = instrument.display_name
            parent.segment = instrument.segment
            parent.expiry = instrument.expiry
            parent.lot_size = instrument.lot_size
            mapped = broker_mapping(instrument, broker) if broker else None
            parent.broker_symbol = mapped.symbol if mapped else None
        self.parents[request.intent_id] = parent
        self.known_intents.add(request.intent_id)
        log.info("Order %s rejected before sending: %s", request.intent_id, reason)
        self._update_parent(parent, force=True)
        return parent
