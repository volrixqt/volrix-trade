from __future__ import annotations

from sqlalchemy import ScalarResult, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import ContractOverride


async def all_overrides(db: AsyncSession) -> ScalarResult[ContractOverride]:
    return await db.scalars(
        select(ContractOverride).order_by(
            ContractOverride.segment, ContractOverride.underlying, ContractOverride.expiry, ContractOverride.id
        )
    )


async def override_by_id(db: AsyncSession, override_id: int) -> ContractOverride | None:
    return await db.get(ContractOverride, override_id)


def add_override(db: AsyncSession, row: ContractOverride) -> None:
    db.add(row)


async def remove_override(db: AsyncSession, row: ContractOverride) -> None:
    await db.delete(row)
