import json
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PAPER = "paper"
OLD_ACCOUNT = 0
OLD_LABEL = "Paper broker"
LABEL = "Paper"
SUMMED = ("booked", "open", "total", "held", "open_legs")


def _json(value):
    if value is None:
        return None
    return json.loads(value) if isinstance(value, str) else value


def _dump(value) -> str:
    return json.dumps(value, separators=(",", ":"))


def _empty_credentials() -> str:
    try:
        from backend.config.settings import settings
        from backend.services.access.crypto import Vault

        return Vault(settings.encryption_key).encrypt({})
    except Exception:
        return ""


def _paper_id(db, create: bool) -> int | None:
    found = db.execute(
        sa.text("SELECT id FROM broker_accounts WHERE broker = :paper ORDER BY id LIMIT 1"), {"paper": PAPER}
    ).scalar()
    if found is not None or not create:
        return found
    taken = set(db.execute(sa.text("SELECT label FROM broker_accounts")).scalars())
    label, number = LABEL, 2
    while label in taken:
        label, number = f"{LABEL} {number}", number + 1
    now = datetime.now(UTC).replace(tzinfo=None)
    db.execute(
        sa.text(
            "INSERT INTO broker_accounts (broker, label, auto_login_enabled, auto_login_time, credentials,"
            " created_at, updated_at) VALUES (:paper, :label, 0, '08:30', :credentials, :now, :now)"
        ),
        {"paper": PAPER, "label": label, "credentials": _empty_credentials(), "now": now},
    )
    return _paper_id(db, False)


def _paper_strategies(db) -> list[tuple[int, dict]]:
    out = []
    for strategy_id, execution in db.execute(sa.text("SELECT id, execution FROM strategies")).all():
        execution = _json(execution) or {}
        if (execution.get("mode") or "paper") == "paper":
            out.append((strategy_id, execution))
    return out


def _has_old_rows(db) -> bool:
    pnl = db.execute(
        sa.text("SELECT 1 FROM strategy_pnl WHERE account_id = :old LIMIT 1"), {"old": OLD_ACCOUNT}
    )
    return pnl.first() is not None or bool(_old_legs(db))


def _old_legs(db) -> list[tuple[str, dict]]:
    out = []
    for uid, snapshot in db.execute(sa.text("SELECT uid, snapshot FROM legs")).all():
        snapshot = _json(snapshot) or {}
        if any(_account(item) == OLD_ACCOUNT for item in snapshot.get("accounts") or []):
            out.append((uid, snapshot))
    return out


def _account(item) -> int | None:
    try:
        return int(item.get("account_id"))
    except (AttributeError, TypeError, ValueError):
        return None


def _remap(items, old: int, new: int) -> list:
    return [{**item, "account_id": new} if _account(item) == old else item for item in items or []]


def _link_paper(db, strategy_id: int, paper_id: int, multiplier: int) -> None:
    links = db.execute(
        sa.text("SELECT account_id, position FROM strategy_accounts WHERE strategy_id = :s"),
        {"s": strategy_id},
    ).all()
    db.execute(
        sa.text("UPDATE strategy_accounts SET enabled = 0 WHERE strategy_id = :s AND account_id != :paper"),
        {"s": strategy_id, "paper": paper_id},
    )
    if any(account_id == paper_id for account_id, _ in links):
        db.execute(
            sa.text(
                "UPDATE strategy_accounts SET multiplier = :m, enabled = 1"
                " WHERE strategy_id = :s AND account_id = :paper"
            ),
            {"m": multiplier, "s": strategy_id, "paper": paper_id},
        )
        return
    position = max((position or 0 for _, position in links), default=-1) + 1
    db.execute(
        sa.text(
            "INSERT INTO strategy_accounts (strategy_id, account_id, multiplier, enabled, position)"
            " VALUES (:s, :paper, :m, 1, :position)"
        ),
        {"s": strategy_id, "paper": paper_id, "m": multiplier, "position": position},
    )


def _merge_pnl(db, paper_id: int) -> None:
    rows = db.execute(
        sa.text(
            "SELECT id, strategy_id, currency, minute, booked, open, total, held, open_legs"
            " FROM strategy_pnl WHERE account_id = :old"
        ),
        {"old": OLD_ACCOUNT},
    ).all()
    for row in rows:
        other = db.execute(
            sa.text(
                "SELECT id, booked, open, total, held, open_legs FROM strategy_pnl"
                " WHERE strategy_id = :s AND account_id = :paper AND currency = :c AND minute = :m"
            ),
            {"s": row.strategy_id, "paper": paper_id, "c": row.currency, "m": row.minute},
        ).first()
        if other is None:
            db.execute(
                sa.text("UPDATE strategy_pnl SET account_id = :paper WHERE id = :id"),
                {"paper": paper_id, "id": row.id},
            )
            continue
        values = {}
        for name in SUMMED:
            mine, theirs = getattr(row, name), getattr(other, name)
            values[name] = None if mine is None and theirs is None else (mine or 0) + (theirs or 0)
        db.execute(
            sa.text(
                "UPDATE strategy_pnl SET booked = :booked, open = :open, total = :total, held = :held,"
                " open_legs = :open_legs WHERE id = :id"
            ),
            {**values, "id": other.id},
        )
        db.execute(sa.text("DELETE FROM strategy_pnl WHERE id = :id"), {"id": row.id})


def upgrade() -> None:
    db = op.get_bind()
    owner = db.execute(sa.text("SELECT 1 FROM users LIMIT 1")).first() is not None
    paper_strategies = _paper_strategies(db)
    needed = bool(paper_strategies) or _has_old_rows(db)
    paper_id = _paper_id(db, create=owner and needed)
    if paper_id is not None:
        for strategy_id, execution in paper_strategies:
            try:
                multiplier = max(1, int(execution.get("paper_multiplier") or 1))
            except (TypeError, ValueError):
                multiplier = 1
            _link_paper(db, strategy_id, paper_id, multiplier)
        _merge_pnl(db, paper_id)
        for uid, snapshot in _old_legs(db):
            snapshot["accounts"] = _remap(snapshot.get("accounts"), OLD_ACCOUNT, paper_id)
            execution = snapshot.get("execution")
            if isinstance(execution, dict):
                execution["accounts"] = _remap(execution.get("accounts"), OLD_ACCOUNT, paper_id)
            db.execute(
                sa.text("UPDATE legs SET snapshot = :snapshot WHERE uid = :uid"),
                {"snapshot": _dump(snapshot), "uid": uid},
            )
        settings = _json(
            db.execute(
                sa.text("SELECT settings FROM broker_accounts WHERE id = :id"), {"id": paper_id}
            ).scalar()
        )
        if isinstance(settings, dict) and "disabled" in settings:
            kept = {k: v for k, v in settings.items() if k != "disabled"}
            db.execute(
                sa.text("UPDATE broker_accounts SET settings = :settings WHERE id = :id"),
                {"settings": _dump(kept) if kept else None, "id": paper_id},
            )
        label_taken = db.execute(
            sa.text("SELECT 1 FROM broker_accounts WHERE label = :label"), {"label": LABEL}
        ).first()
        if not label_taken:
            db.execute(
                sa.text("UPDATE broker_accounts SET label = :label WHERE id = :id AND label = :old"),
                {"label": LABEL, "id": paper_id, "old": OLD_LABEL},
            )
    for strategy_id, execution in db.execute(sa.text("SELECT id, execution FROM strategies")).all():
        execution = _json(execution) or {}
        if "mode" in execution or "paper_multiplier" in execution:
            kept = {k: v for k, v in execution.items() if k not in ("mode", "paper_multiplier")}
            db.execute(
                sa.text("UPDATE strategies SET execution = :execution WHERE id = :id"),
                {"execution": _dump(kept), "id": strategy_id},
            )


def downgrade() -> None:
    db = op.get_bind()
    paper_id = _paper_id(db, create=False)
    brokers = dict(db.execute(sa.text("SELECT id, broker FROM broker_accounts")).all())
    links: dict[int, list] = {}
    for strategy_id, account_id, multiplier, enabled in db.execute(
        sa.text("SELECT strategy_id, account_id, multiplier, enabled FROM strategy_accounts")
    ).all():
        links.setdefault(strategy_id, []).append((account_id, multiplier, enabled))
    for strategy_id, execution in db.execute(sa.text("SELECT id, execution FROM strategies")).all():
        execution = _json(execution) or {}
        enabled = [(a, m) for a, m, on in links.get(strategy_id, []) if on]
        paper = [m for a, m in enabled if brokers.get(a) == PAPER]
        real = [a for a, _ in enabled if brokers.get(a) != PAPER]
        execution["mode"] = "live" if real else "paper"
        execution["paper_multiplier"] = paper[0] if paper and not real else 1
        db.execute(
            sa.text("UPDATE strategies SET execution = :execution WHERE id = :id"),
            {"execution": _dump(execution), "id": strategy_id},
        )
    if paper_id is None:
        return
    for uid, snapshot in db.execute(sa.text("SELECT uid, snapshot FROM legs WHERE mode = 'paper'")).all():
        snapshot = _json(snapshot) or {}
        snapshot["accounts"] = _remap(snapshot.get("accounts"), paper_id, OLD_ACCOUNT)
        execution = snapshot.get("execution")
        if isinstance(execution, dict):
            execution["accounts"] = _remap(execution.get("accounts"), paper_id, OLD_ACCOUNT)
        db.execute(
            sa.text("UPDATE legs SET snapshot = :snapshot WHERE uid = :uid"),
            {"snapshot": _dump(snapshot), "uid": uid},
        )
