from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from brokers import BROKERS
from brokers.paper.client import SESSION_DAYS
from core.scheduling.autologin import format_time, parse_login_time

from ...database import accounts as queries
from ...database.session import utcnow
from ...models import OWNER_ID, BrokerAccount
from .accounts_clients import AppSource, broker_client, vault
from .accounts_sessions import open_session

PAPER_BROKER = "paper"
PAPER_LABEL = "Paper"
PAPER_KEPT = "The Paper account can't be {what}: every paper trade runs on it."


async def _free_label(db: AsyncSession, label: str) -> str:
    taken = set(await queries.labels_starting_with(db, label))
    if label not in taken:
        return label
    number = 2
    while f"{label} {number}" in taken:
        number += 1
    return f"{label} {number}"


def is_paper_account(account: BrokerAccount) -> bool:
    return account.broker == PAPER_BROKER


async def ensure_paper_account(source: AppSource, db: AsyncSession) -> BrokerAccount | None:
    if await queries.user_by_id(db, OWNER_ID) is None:
        return None
    account = await queries.first_account_of(db, PAPER_BROKER)
    if account is not None:
        return None
    now = utcnow()
    created = BrokerAccount(
        broker=PAPER_BROKER,
        label=await _free_label(db, PAPER_LABEL),
        auto_login_enabled=False,
        auto_login_time=format_time(parse_login_time(None)),
        credentials=vault(source).encrypt({}),
        created_at=now,
        updated_at=now,
    )
    open_session(source, created, await broker_client(source, PAPER_BROKER).auto_login({}), now)
    queries.add_account(db, created)
    await db.flush()
    return created


async def keep_paper_sessions(source: AppSource, db: AsyncSession) -> list[int]:
    simulated = [name for name, entry in BROKERS.items() if entry.spec.simulated]
    renew_before = utcnow() + timedelta(days=SESSION_DAYS // 2)
    renewed = []
    for account in await queries.accounts_of_brokers(db, simulated):
        if account.session and account.session_expires_at and account.session_expires_at > renew_before:
            continue
        open_session(source, account, await broker_client(source, account.broker).auto_login({}))
        renewed.append(account.id)
    return renewed
