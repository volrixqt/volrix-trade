from __future__ import annotations

from datetime import datetime

from sqlalchemy import CursorResult, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import OAuthClient, OAuthCode


async def client_by_id(db: AsyncSession, client_id: str) -> OAuthClient | None:
    return await db.get(OAuthClient, client_id)


def add_client(db: AsyncSession, row: OAuthClient) -> None:
    db.add(row)


async def delete_unclaimed_clients(db: AsyncSession, before: datetime) -> None:
    await db.execute(
        delete(OAuthClient).where(OAuthClient.last_used_at.is_(None), OAuthClient.created_at < before)
    )


async def unclaimed_client_count(db: AsyncSession) -> int:
    return (
        await db.scalar(
            select(func.count()).select_from(OAuthClient).where(OAuthClient.last_used_at.is_(None))
        )
        or 0
    )


async def unclaimed_clients_from(db: AsyncSession, address: str) -> int:
    query = (
        select(func.count())
        .select_from(OAuthClient)
        .where(OAuthClient.last_used_at.is_(None), OAuthClient.address == address)
    )
    return await db.scalar(query) or 0


def add_code(db: AsyncSession, row: OAuthCode) -> None:
    db.add(row)


async def code_by_hash(db: AsyncSession, code_hash: str) -> OAuthCode | None:
    return await db.get(OAuthCode, code_hash)


async def take_code(db: AsyncSession, code_hash: str) -> CursorResult:
    return await db.execute(delete(OAuthCode).where(OAuthCode.code_hash == code_hash))


async def delete_expired_codes(db: AsyncSession, now: datetime) -> None:
    await db.execute(delete(OAuthCode).where(OAuthCode.expires_at <= now))
