from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...database import accounts as account_queries
from ...database import accounts_usage as queries
from ...models import BrokerAccount

ACTIVE_STATES = ("starting", "running", "waiting", "stopping")
SHOWN = 4


@dataclass(frozen=True)
class LegUse:
    uid: str
    strategy: str
    symbol: str
    instrument: str
    held: int
    working: int


@dataclass(frozen=True)
class OrderUse:
    intent_id: str
    strategy: str | None
    symbol: str
    instrument: str
    status: str


@dataclass
class AccountUse:
    account_id: int
    label: str
    running: list[str] = field(default_factory=list)
    linked: list[str] = field(default_factory=list)
    legs: list[LegUse] = field(default_factory=list)
    orders: list[OrderUse] = field(default_factory=list)

    @property
    def in_use(self) -> bool:
        return bool(self.running or self.legs or self.orders)

    @property
    def strategies(self) -> list[str]:
        return list(dict.fromkeys([*self.running, *(leg.strategy for leg in self.legs)]))

    def on(self, symbol: str, instrument: str | None = None) -> AccountUse:
        def matches(item: LegUse | OrderUse) -> bool:
            return item.symbol.upper() == symbol.upper() or (instrument is not None and item.instrument == instrument)

        return replace(
            self,
            running=[],
            linked=[],
            legs=[leg for leg in self.legs if matches(leg)],
            orders=[order for order in self.orders if matches(order)],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "label": self.label,
            "running": self.running,
            "linked": self.linked,
            "legs": [
                {"uid": leg.uid, "strategy": leg.strategy, "symbol": leg.symbol, "held": leg.held, "working": leg.working}
                for leg in self.legs
            ],
            "orders": [
                {"intent_id": o.intent_id, "strategy": o.strategy, "symbol": o.symbol, "status": o.status}
                for o in self.orders
            ],
            "counts": {
                "running": len(self.running),
                "linked": len(self.linked),
                "legs": len(self.legs),
                "orders": len(self.orders),
            },
        }


def _strategy_key(value: str | int | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _held(entry: dict[str, Any]) -> int:
    try:
        return max(int(entry.get("entered") or 0) - int(entry.get("exited") or 0), 0)
    except (TypeError, ValueError):
        return 0


def _working(entry: dict[str, Any]) -> int:
    return sum(1 for order in entry.get("orders") or [] if isinstance(order, dict) and not order.get("final"))


async def account_use(db: AsyncSession, account: BrokerAccount | int) -> AccountUse:
    if isinstance(account, int):
        row = await account_queries.account_by_id(db, account)
        account_id, label = account, row.label if row else f"Account {account}"
    else:
        account_id, label = account.id, account.label
    use = AccountUse(account_id=account_id, label=label)
    links = await queries.strategy_links_of(db, account_id)
    for name, desired, state, enabled in links:
        use.linked.append(name)
        if enabled and (desired == "running" or state in ACTIVE_STATES):
            use.running.append(name)

    names = {sid: name for sid, name in await queries.strategy_names(db)}

    def strategy_name(value: str | int | None, fallback: str | None = None) -> str:
        key = _strategy_key(value)
        return names.get(key) if key in names else fallback or f"Strategy {value}"

    legs = await queries.open_legs(db)
    for leg in legs:
        snapshot = leg.snapshot or {}
        for entry in snapshot.get("accounts") or []:
            if not isinstance(entry, dict) or _strategy_key(entry.get("account_id")) != account_id:
                continue
            held, working = _held(entry), _working(entry)
            if held > 0 or working > 0:
                use.legs.append(
                    LegUse(
                        uid=leg.uid,
                        strategy=strategy_name(leg.strategy_id, snapshot.get("strategy_name")),
                        symbol=str(snapshot.get("display") or leg.symbol or leg.instrument),
                        instrument=leg.instrument,
                        held=held,
                        working=working,
                    )
                )
    orders = await queries.open_orders_of(db, account_id)
    for order in orders:
        use.orders.append(
            OrderUse(
                intent_id=order.intent_id,
                strategy=strategy_name(order.strategy_id) if order.strategy_id else None,
                symbol=order.broker_symbol or order.instrument_name or order.instrument,
                instrument=order.instrument,
                status=order.status,
            )
        )
    return use


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def quoted(names: Iterable[str]) -> str:
    items = [f"“{name}”" for name in names]
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} and {items[-1]}"


def _symbols(items: Iterable[LegUse | OrderUse]) -> str:
    symbols = list(dict.fromkeys(item.symbol for item in items))
    shown = ", ".join(symbols[:SHOWN])
    return f"{shown} and {len(symbols) - SHOWN} more" if len(symbols) > SHOWN else shown


def describe(use: AccountUse, linked: bool = False) -> str:
    by_strategy: dict[str, list[LegUse]] = {}
    for leg in use.legs:
        by_strategy.setdefault(leg.strategy, []).append(leg)
    names = [*use.running, *(use.linked if linked else []), *by_strategy]
    sentences = []
    idle: list[str] = []
    for name in dict.fromkeys(names):
        legs = by_strategy.get(name, [])
        holds = f"holds {plural(len(legs), 'open leg')} ({_symbols(legs)})" if legs else ""
        if name in use.running:
            verb = f"is running on {use.label}"
        elif linked and name in use.linked and not legs:
            idle.append(name)
            continue
        elif linked and name in use.linked:
            verb = f"uses {use.label}"
        else:
            sentences.append(f"“{name}” {holds} on {use.label}.")
            continue
        sentences.append(f"“{name}” {verb}{f' and {holds}' if holds else ''}.")
    if idle:
        shown = quoted(idle[:SHOWN])
        if len(idle) > SHOWN:
            shown = f"{', '.join(f'“{name}”' for name in idle[:SHOWN])} and {len(idle) - SHOWN} more"
        verb = "uses" if len(idle) == 1 else "use"
        sentences.append(f"{shown} {verb} {use.label}.")
    if use.orders:
        verb = "is" if len(use.orders) == 1 else "are"
        sentences.append(
            f"{plural(len(use.orders), 'order')} on {use.label} {verb} still working ({_symbols(use.orders)})."
        )
    return " ".join(sentences)


def _steps(steps: list[str]) -> str:
    if len(steps) <= 1:
        return "".join(steps)
    return f"{', '.join(steps[:-1])} and {steps[-1]}"


def delete_refusal(use: AccountUse) -> str | None:
    if not (use.linked or use.legs or use.orders):
        return None
    steps = []
    if use.linked:
        steps.append(f"take this account off {'that strategy' if len(use.linked) == 1 else 'those strategies'}")
    if use.legs:
        steps.append(f"close or Mark flat {'the open leg' if len(use.legs) == 1 else 'the open legs'}")
    if use.orders:
        steps.append(f"cancel {'the working order' if len(use.orders) == 1 else 'the working orders'}")
    return (
        f"{describe(use, linked=True)} Deleting {use.label} would also delete its strategy links and order "
        f"history. First {_steps(steps)}."
    )


def disable_refusal(use: AccountUse) -> str | None:
    if not use.in_use:
        return None
    steps = []
    if use.running:
        them = "it" if len(use.running) == 1 else "them"
        steps.append(f"stop {them} or take this account off {them}")
    if use.legs:
        steps.append(f"close or Mark flat {'the open leg' if len(use.legs) == 1 else 'the open legs'}")
    if use.orders:
        steps.append(f"cancel {'the working order' if len(use.orders) == 1 else 'the working orders'}")
    return f"{describe(use)} First {_steps(steps)}, so open positions can still be exited."


CHANGES = {
    "logout": "Logging out stops every order on {label}, exits included, until you log in again.",
    "app": "Changing the app credentials logs {label} out: no order goes through, exits included, "
    "until you log in again.",
    "static_ip": "Changing the static IP sends {label}'s orders from another address; the broker refuses "
    "them if that address isn't registered with it.",
}
FORCED = {
    "logout": "logged out",
    "app": "app credentials changed",
    "static_ip": "static IP changed",
}


def change_warning(use: AccountUse, changes: list[str]) -> str:
    return " ".join([describe(use), *(CHANGES[change].format(label=use.label) for change in changes)])


__all__ = [
    "ACTIVE_STATES",
    "FORCED",
    "AccountUse",
    "LegUse",
    "OrderUse",
    "account_use",
    "change_warning",
    "delete_refusal",
    "describe",
    "disable_refusal",
    "plural",
    "quoted",
]
