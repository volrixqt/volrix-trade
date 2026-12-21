from __future__ import annotations

from typing import Any

from fastapi import Request

from ...database import monitor_exits as queries
from ...database.session import read_session
from ..strategies import strategies_legs


async def exit_legs(
    request: Request, db, account_id: int | None, strategy_id: int | None = None
) -> dict[str, Any]:
    async with read_session(db) as reader:
        rows = list(await queries.open_legs(reader, strategy_id))
    targets: list[tuple[str, int, str | None]] = []
    for row in rows:
        for account in (row.snapshot or {}).get("accounts") or []:
            try:
                held = int(account.get("entered") or 0) - int(account.get("exited") or 0)
                aid = int(account.get("account_id"))
            except (TypeError, ValueError):
                continue
            if held > 0 and (account_id is None or aid == account_id):
                targets.append((row.uid, aid, row.symbol or (row.snapshot or {}).get("symbol")))
    replies = await strategies_legs.legs_many(
        request, [("account_exit", {"uid": uid, "account_id": aid}) for uid, aid, _ in targets]
    )
    results = []
    for (uid, aid, symbol), reply in zip(targets, replies, strict=True):
        if isinstance(reply, Exception):
            results.append(
                {"uid": uid, "account_id": aid, "ok": False, "error": strategies_legs.failure_text(reply)}
            )
            continue
        snapshot = reply.get("leg") if isinstance(reply.get("leg"), dict) else {}
        results.append(
            {"uid": uid, "account_id": aid, "ok": True, "symbol": snapshot.get("symbol") or symbol}
        )
    if any(not isinstance(reply, Exception) for reply in replies):
        await strategies_legs.store_replies(
            db, [reply for reply in replies if not isinstance(reply, Exception)]
        )
    return {
        "requested": len(targets),
        "sent": sum(1 for r in results if r["ok"]),
        "failed": [r for r in results if not r["ok"]],
        "results": results,
    }
