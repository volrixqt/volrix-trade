from __future__ import annotations

from sqlalchemy import ScalarResult, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, StaticIp, Update


async def static_ip_by_id(db: AsyncSession, static_ip_id: int) -> StaticIp | None:
    return await db.get(StaticIp, static_ip_id)


async def accounts_on(db: AsyncSession, static_ip_id: int) -> ScalarResult[BrokerAccount]:
    return await db.scalars(
        select(BrokerAccount)
        .where(BrokerAccount.static_ip_id == static_ip_id)
        .order_by(BrokerAccount.created_at)
    )


async def static_ip_id_by_label(db: AsyncSession, label: str) -> int | None:
    return await db.scalar(select(StaticIp.id).where(StaticIp.label == label))


async def release_dedupe_key(db: AsyncSession, dedupe_key: str) -> None:
    await db.execute(update(Update).where(Update.dedupe_key == dedupe_key).values(dedupe_key=None))


async def all_static_ips(db: AsyncSession) -> ScalarResult[StaticIp]:
    return await db.scalars(select(StaticIp).order_by(StaticIp.created_at, StaticIp.id))


def add_static_ip(db: AsyncSession, row: StaticIp) -> None:
    db.add(row)


async def remove_static_ip(db: AsyncSession, row: StaticIp) -> None:
    await db.delete(row)
