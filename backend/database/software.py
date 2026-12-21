from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, Leg, Order, Strategy, TestOrder


async def activity(db: AsyncSession):
    return (
        await db.execute(
            select(
                select(Strategy.id)
                .where((Strategy.desired_state != "stopped") | (Strategy.state != "stopped"))
                .exists(),
                select(Leg.uid).where(~Leg.final | Leg.attention).exists(),
                select(Order.id).where(~Order.final).exists(),
                select(TestOrder.id)
                .where(TestOrder.state.not_in(("filled", "cancelled", "rejected")))
                .exists(),
                select(BrokerAccount.id).where(BrokerAccount.broker != "paper").exists(),
            )
        )
    ).one()
