from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import TestOrder


async def latest_test_orders(db: AsyncSession, account_id: int) -> ScalarResult[TestOrder]:
    return await db.scalars(
        select(TestOrder).where(TestOrder.account_id == account_id).order_by(TestOrder.id.desc()).limit(5)
    )


async def pending_test_order_id(db: AsyncSession, account_id: int) -> int | None:
    return await db.scalar(
        select(TestOrder.id).where(TestOrder.account_id == account_id, TestOrder.state == "pending")
    )


def add_test_order(db: AsyncSession, order: TestOrder) -> None:
    db.add(order)


async def test_order_by_id(db: AsyncSession, order_id: int) -> TestOrder | None:
    return await db.get(TestOrder, order_id)
