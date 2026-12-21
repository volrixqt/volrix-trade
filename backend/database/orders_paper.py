from __future__ import annotations

from collections.abc import Collection
from datetime import datetime

from sqlalchemy import ScalarResult, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, PaperOrder


async def logged_in_accounts(db: AsyncSession, broker: str, now: datetime) -> ScalarResult[BrokerAccount]:
    return await db.scalars(
        select(BrokerAccount).where(
            BrokerAccount.broker == broker,
            BrokerAccount.session.is_not(None),
            BrokerAccount.session_expires_at > now,
        )
    )


async def account_by_id(db: AsyncSession, account_id: int) -> BrokerAccount | None:
    return await db.get(BrokerAccount, account_id)


async def order_by_client(db: AsyncSession, account_id: int, client_id: str) -> PaperOrder | None:
    return await db.scalar(
        select(PaperOrder).where(PaperOrder.account_id == account_id, PaperOrder.client_id == client_id)
    )


def add_order(db: AsyncSession, row: PaperOrder) -> None:
    db.add(row)


async def live_orders(db: AsyncSession, account_id: int, live: Collection[str]) -> ScalarResult[PaperOrder]:
    return await db.scalars(
        select(PaperOrder).where(PaperOrder.account_id == account_id, PaperOrder.status.in_(live))
    )


async def orders_live_or_since(
    db: AsyncSession, account_id: int, live: Collection[str], since: datetime
) -> ScalarResult[PaperOrder]:
    return await db.scalars(
        select(PaperOrder)
        .where(
            PaperOrder.account_id == account_id,
            or_(PaperOrder.status.in_(live), PaperOrder.updated_at >= since),
        )
        .order_by(PaperOrder.id)
    )


async def filled_orders(db: AsyncSession, account_id: int) -> ScalarResult[PaperOrder]:
    return await db.scalars(
        select(PaperOrder)
        .where(PaperOrder.account_id == account_id, PaperOrder.filled_qty > 0)
        .order_by(PaperOrder.id)
    )


async def order_by_id(db: AsyncSession, order_id: int) -> PaperOrder | None:
    return await db.get(PaperOrder, order_id)
