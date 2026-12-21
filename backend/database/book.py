from sqlalchemy import Result, ScalarResult, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, ChildOrder, TestOrder


async def placed_children(db: AsyncSession, pairs: list[tuple[int, str]]) -> Result:
    return await db.execute(
        select(
            ChildOrder.account_id, ChildOrder.broker_order_id, ChildOrder.client_id, ChildOrder.intent_id
        ).where(tuple_(ChildOrder.account_id, ChildOrder.broker_order_id).in_(pairs))
    )


async def placed_test_orders(db: AsyncSession, pairs: list[tuple[int, str]]) -> Result:
    return await db.execute(
        select(TestOrder.account_id, TestOrder.broker_order_id, TestOrder.tag).where(
            tuple_(TestOrder.account_id, TestOrder.broker_order_id).in_(pairs)
        )
    )


async def accounts_by_creation(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount).order_by(BrokerAccount.created_at))
