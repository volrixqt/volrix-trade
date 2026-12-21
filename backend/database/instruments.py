from __future__ import annotations

from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, InstrumentSource


async def instrument_sources(db: AsyncSession) -> ScalarResult[InstrumentSource]:
    return await db.scalars(select(InstrumentSource))


async def account_broker_names(db: AsyncSession) -> ScalarResult[str]:
    return await db.scalars(select(BrokerAccount.broker).distinct())


async def instrument_source(db: AsyncSession, source: str) -> InstrumentSource | None:
    return await db.get(InstrumentSource, source)


def add_instrument_source(db: AsyncSession, row: InstrumentSource) -> None:
    db.add(row)
