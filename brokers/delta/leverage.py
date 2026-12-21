from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from core.trading import leverage as rules

from ..shared.base import Answer, UnreadableAnswer
from . import api

PATH = "/v2/products/{product_id}/orders/leverage"
PRODUCT = "/v2/products/{symbol}"


@dataclass(frozen=True)
class Leverage:
    product_id: int
    value: Decimal
    order_margin: Decimal | None = None


@dataclass(frozen=True)
class Limits:
    product_id: int
    symbol: str
    contract_type: str
    maximum: Decimal | None


def number(value: Any) -> Decimal | None:
    try:
        out = Decimal(str(value))
    except (InvalidOperation, TypeError):
        return None
    return out.normalize() if out.is_finite() else None


def parse(result: Any, product_id: int, answer: Answer | None = None) -> Leverage:
    value = number(result.get("leverage")) if isinstance(result, dict) else None
    if value is None:
        raise UnreadableAnswer(
            "Delta answered without the product's leverage.", reply=answer.reply if answer else None
        )
    return Leverage(product_id, value, number(result.get("order_margin")))


async def read(client: httpx.AsyncClient, credentials: dict[str, str], product_id: int) -> Leverage:
    result, answer = await api.send(client, "GET", PATH.format(product_id=product_id), credentials)
    return parse(result, product_id, answer)


async def change(
    client: httpx.AsyncClient, credentials: dict[str, str], product_id: int, value: Decimal
) -> Leverage:
    result, answer = await api.send(
        client,
        "POST",
        PATH.format(product_id=product_id),
        credentials,
        payload={"leverage": rules.text(value)},
    )
    return parse(result, product_id, answer)


async def limits(client: httpx.AsyncClient, symbol: str) -> Limits:
    result, answer = await api.public_send(client, PRODUCT.format(symbol=symbol))
    if not isinstance(result, dict) or result.get("id") is None:
        raise UnreadableAnswer(f"Delta didn't describe {symbol}.", reply=answer.reply)
    return Limits(
        product_id=int(result["id"]),
        symbol=str(result.get("symbol") or symbol),
        contract_type=str(result.get("contract_type") or ""),
        maximum=rules.maximum(result.get("initial_margin")),
    )
