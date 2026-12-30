from __future__ import annotations

from datetime import datetime

from sqlalchemy import ScalarResult, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import BrokerAccount, BrokerLoginState, Setting, User


async def account_by_id(db: AsyncSession, account_id: int) -> BrokerAccount | None:
    return await db.get(BrokerAccount, account_id)


async def user_by_id(db: AsyncSession, user_id: int) -> User | None:
    return await db.get(User, user_id)


async def labels_starting_with(db: AsyncSession, label: str) -> ScalarResult[str]:
    return await db.scalars(select(BrokerAccount.label).where(BrokerAccount.label.startswith(label)))


async def first_account_of(db: AsyncSession, broker: str) -> BrokerAccount | None:
    return await db.scalar(select(BrokerAccount).where(BrokerAccount.broker == broker).limit(1))


async def first_account_id_of(db: AsyncSession, broker: str) -> int | None:
    return await db.scalar(select(BrokerAccount.id).where(BrokerAccount.broker == broker).limit(1))


async def count_accounts_of(db: AsyncSession, broker: str) -> int | None:
    return await db.scalar(
        select(func.count()).select_from(BrokerAccount).where(BrokerAccount.broker == broker)
    )


async def accounts_of_brokers(db: AsyncSession, brokers: list[str]) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount).where(BrokerAccount.broker.in_(brokers)))


async def other_accounts_of(db: AsyncSession, broker: str, account_id: int) -> ScalarResult[BrokerAccount]:
    return await db.scalars(
        select(BrokerAccount).where(BrokerAccount.broker == broker, BrokerAccount.id != account_id)
    )


async def same_logins(db: AsyncSession) -> dict[int, list[int]]:
    rows = await db.execute(
        select(BrokerAccount.id, BrokerAccount.broker, BrokerAccount.broker_client_id)
        .where(BrokerAccount.broker_client_id.is_not(None))
        .order_by(BrokerAccount.id)
    )
    logins: dict[tuple[str, str], list[int]] = {}
    for account_id, broker, client_id in rows:
        logins.setdefault((broker, client_id.upper()), []).append(account_id)
    return {account_id: ids for ids in logins.values() if len(ids) > 1 for account_id in ids}


async def accounts_by_creation(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return await db.scalars(select(BrokerAccount).order_by(BrokerAccount.created_at))


async def accounts_with_session(db: AsyncSession, broker: str, now: datetime) -> ScalarResult[BrokerAccount]:
    return await db.scalars(
        select(BrokerAccount)
        .where(BrokerAccount.broker == broker, BrokerAccount.session_expires_at > now)
        .order_by(BrokerAccount.session_expires_at.desc())
    )


async def auto_login_accounts(db: AsyncSession) -> ScalarResult[BrokerAccount]:
    return await db.scalars(
        select(BrokerAccount).where(BrokerAccount.auto_login_enabled.is_(True)).order_by(BrokerAccount.id)
    )


async def accounts_expiring(
    db: AsyncSession, brokers: list[str], now: datetime, until: datetime
) -> ScalarResult[BrokerAccount]:
    return await db.scalars(
        select(BrokerAccount)
        .where(
            BrokerAccount.broker.in_(brokers),
            BrokerAccount.session_expires_at > now,
            BrokerAccount.session_expires_at <= until,
        )
        .order_by(BrokerAccount.id)
    )


async def account_id_by_label(db: AsyncSession, label: str) -> int | None:
    return await db.scalar(select(BrokerAccount.id).where(BrokerAccount.label == label))


def add_account(db: AsyncSession, row: BrokerAccount) -> None:
    db.add(row)


async def remove_account(db: AsyncSession, row: BrokerAccount) -> None:
    await db.delete(row)


async def delete_setting(db: AsyncSession, key: str) -> None:
    await db.execute(delete(Setting).where(Setting.key == key))


async def login_state(db: AsyncSession, state: str) -> BrokerLoginState | None:
    return await db.get(BrokerLoginState, state)


async def pending_login_states(
    db: AsyncSession, broker: str, now: datetime
) -> ScalarResult[BrokerLoginState]:
    return await db.scalars(
        select(BrokerLoginState)
        .join(BrokerAccount, BrokerAccount.id == BrokerLoginState.account_id)
        .where(BrokerAccount.broker == broker, BrokerLoginState.expires_at > now)
    )


async def waiting_login_state(
    db: AsyncSession, account_id: int, now: datetime, state: str | None
) -> BrokerLoginState | None:
    query = select(BrokerLoginState).where(
        BrokerLoginState.account_id == account_id, BrokerLoginState.expires_at > now
    )
    if state:
        query = query.where(BrokerLoginState.state == state)
    return await db.scalar(query.limit(1))


def add_login_state(db: AsyncSession, row: BrokerLoginState) -> None:
    db.add(row)


async def remove_login_state(db: AsyncSession, row: BrokerLoginState) -> None:
    await db.delete(row)


async def delete_login_states_until(db: AsyncSession, now: datetime) -> None:
    await db.execute(delete(BrokerLoginState).where(BrokerLoginState.expires_at <= now))


async def delete_login_states_of(db: AsyncSession, account_id: int) -> None:
    await db.execute(delete(BrokerLoginState).where(BrokerLoginState.account_id == account_id))
