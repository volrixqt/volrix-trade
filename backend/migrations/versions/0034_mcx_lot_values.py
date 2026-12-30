import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (exchange lot, rupees per lot for a 1 point move) of commodities quoted in a different unit from their lot.
LOTS = {
    "ALUMINI": (1, 1000),
    "ALUMINIUM": (5, 5000),
    "COTTONOIL": (5, 500),
    "GOLD": (1, 100),
    "GOLDGUINEA": (8, 1),
    "GOLDM": (100, 10),
    "GOLDTEN": (10, 1),
    "KAPAS": (4, 200),
    "LEAD": (5, 5000),
    "LEADMINI": (1, 1000),
    "SILVER100": (100, 10),
    "SUNOIL": (5, 500),
    "ZINC": (5, 5000),
    "ZINCMINI": (1, 1000),
}


def _scaled(value: object, factor: float) -> object:
    return round(value * factor, 2) if isinstance(value, int | float) and not isinstance(value, bool) else value


def _run(forward: bool) -> None:
    db = op.get_bind()
    rows = db.execute(sa.text("SELECT uid, snapshot FROM legs WHERE instrument LIKE 'MCX_FO:%'")).all()
    for uid, raw in rows:
        try:
            leg = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(leg, dict):
            continue
        known = LOTS.get(str(leg.get("display") or "").partition(" ")[0].upper())
        if known is None:
            continue
        old, new = known if forward else known[::-1]
        if leg.get("lot_size") != old:
            continue
        factor = new / old
        leg["lot_size"] = new
        leg["qty"] = _scaled(leg.get("qty"), factor)
        leg["booked_pnl"] = _scaled(leg.get("booked_pnl"), factor)
        for account in leg.get("accounts") or []:
            if isinstance(account, dict):
                account["pnl"] = _scaled(account.get("pnl"), factor)
        db.execute(
            sa.text("UPDATE legs SET snapshot = :snapshot WHERE uid = :uid"),
            {"snapshot": json.dumps(leg), "uid": uid},
        )
        # A trade whose version differs from its leg is rebuilt, with its P&L and charges, on the next build.
        # Trades with an exit entered by hand are never rebuilt, so their P&L is corrected here.
        db.execute(
            sa.text(
                "UPDATE strategy_trades SET leg_version = -1 "
                "WHERE leg_uid = :uid AND json_extract(recon, '$.manual') IS NULL"
            ),
            {"uid": uid},
        )
        db.execute(
            sa.text(
                "UPDATE strategy_trades SET lot_size = :new, qty = lots * :new, "
                "gross_pnl = round(gross_pnl * :factor, 2), "
                "net_pnl = round(gross_pnl * :factor - transaction_cost - brokerage, 2) "
                "WHERE leg_uid = :uid AND json_extract(recon, '$.manual') IS NOT NULL"
            ),
            {"uid": uid, "new": new, "factor": factor},
        )


def upgrade() -> None:
    _run(True)


def downgrade() -> None:
    _run(False)
