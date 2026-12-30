from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from brokers.shared.orders import OrderSpec
from core.trading.orders import OrderInvalid, OrderRequest, Status, client_id, is_final, slices

from ..models.orders import Child, Parent

log = logging.getLogger("volrix.engine")


def parse_status(value: Any) -> Status:
    try:
        return Status(str(value))
    except ValueError:
        return Status.PENDING


def stored_price(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value)) if value not in (None, "") else None
    except ArithmeticError:
        return None


class RecoveryMixin:
    def resume(self, orders: list[dict[str, Any]], intent_ids: list[str], modify_ids: list[str] = ()) -> int:
        self.known_intents.update(intent_ids)
        self.known_modifies.update(modify_ids)
        resumed = 0
        for data in orders:
            if data.get("intent_id") in self.parents:
                continue
            try:
                request = OrderRequest.from_dict(data)
            except OrderInvalid:
                log.error("Can't resume order %s", data.get("intent_id"))
                continue
            broker = data.get("broker")
            if broker not in self.adapters:
                continue
            multiplier = int(data.get("multiplier") or 1)
            max_child = int(data.get("max_child") or request.quantity)
            spec = OrderSpec(
                client_id="",
                segment=data.get("segment") or request.instrument.split(":")[0],
                exchange=data.get("broker_exchange") or "",
                symbol=data.get("broker_symbol") or "",
                token=data.get("broker_token") or "",
                side=request.side,
                quantity=0,
                order_type=data.get("sent_order_type") or request.order_type,
                product=request.product,
                validity=request.validity,
                price=stored_price(data.get("sent_price")) or request.price,
                trigger_price=request.trigger_price,
                after_market=request.after_market,
                reference_price=request.reference_price,
                protection=stored_price(data.get("protection")),
            )
            parent = Parent(
                request=request,
                broker=broker,
                instrument_name=data.get("instrument_name"),
                broker_symbol=data.get("broker_symbol"),
                segment=data.get("segment"),
                lot_size=data.get("lot_size"),
                multiplier=multiplier,
                max_child=max_child,
                planned=slices(request.quantity, max_child),
                template=spec,
                version=int(data.get("version") or 0),
            )
            if data.get("leverage"):
                parent.leverage = Decimal(str(data["leverage"]))
            if data.get("expiry"):
                parent.expiry = date.fromisoformat(data["expiry"])
            if data.get("created_at"):
                parent.created_at = datetime.fromisoformat(data["created_at"])
            account = self.account(request.account_id, broker)
            known = {c["seq"]: c for c in data.get("children") or []}
            for seq, quantity in enumerate(parent.planned, start=1):
                stored = known.get(seq)
                child = Child(
                    client_id=client_id(request.intent_id, seq),
                    seq=seq,
                    intent_id=request.intent_id,
                    account_id=request.account_id,
                    quantity=quantity,
                    broker_quantity=quantity * multiplier,
                    spec=spec.with_(
                        client_id=client_id(request.intent_id, seq),
                        quantity=quantity * multiplier,
                        order_type=(stored or {}).get("order_type") or spec.order_type,
                        protection=stored_price((stored or {}).get("protection")) or spec.protection,
                    ),
                    pending_qty=quantity,
                    recovering=stored is None,
                    uncertain_since=self.clock.now() if stored is None else None,
                )
                if stored:
                    child.status = parse_status(stored["status"])
                    child.filled_qty = int(stored.get("filled_qty") or 0)
                    child.pending_qty = int(stored.get("pending_qty") or 0)
                    child.cancelled_qty = int(stored.get("cancelled_qty") or 0)
                    child.average_price = (
                        Decimal(stored["average_price"]) if stored.get("average_price") else None
                    )
                    child.broker_order_id = stored.get("broker_order_id")
                    child.exchange_order_id = stored.get("exchange_order_id")
                    child.broker_status = stored.get("broker_status")
                    child.reason = stored.get("reason")
                    child.error = stored.get("error") if isinstance(stored.get("error"), dict) else None
                    child.version = int(stored.get("version") or 0)
                    child.modifications = int(stored.get("modifications") or 0)
                    if child.broker_order_id is None and not is_final(child.status):
                        child.uncertain_since = self.clock.now()
                parent.children.append(child)
                if not is_final(child.status):
                    account.tracked[child.client_id] = child
            self.parents[request.intent_id] = parent
            parent.cancel_requested = bool(data.get("cancel_requested"))
            self._update_parent(parent, force=True)
            self.known_intents.add(request.intent_id)
            if parent.cancel_requested:
                for child in parent.children:
                    if not is_final(child.status) and not child.recovering:
                        self._spawn(self._cancel_child(parent, child), f"cancel {child.client_id}")
            resumed += 1
            log.info("Resumed order %s (%d children)", request.intent_id, len(parent.children))
        for account in self.accounts.values():
            if account.tracked and (account.poller is None or account.poller.done()):
                account.poller = self._spawn(self._poll(account), f"poll {account.broker}#{account.id}")
        return resumed
