from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from ..streams import Selection, Universe
from ..streams.resolve import ExpiryRule
from .settings import MarketDataSettings
from .settings import load as load_settings


@dataclass(frozen=True)
class Source:
    id: int
    broker: str
    label: str
    logged_in: bool


@dataclass
class PlanInputs:
    selections: list[Selection] = field(default_factory=list)
    universes: dict[str, Universe] = field(default_factory=dict)
    sources: list[Source] = field(default_factory=list)
    settings: MarketDataSettings = field(default_factory=MarketDataSettings)
    calendar: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "selections": [selection_row(s) for s in self.selections],
            "universes": [universe_row(u) for u in self.universes.values()],
            "sources": [[s.id, s.broker, s.label, s.logged_in] for s in self.sources],
            "settings": self.settings.to_dict(),
            "calendar": self.calendar,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PlanInputs:
        universes = [row_universe(row) for row in data.get("universes") or []]
        return cls(
            selections=[row_selection(row) for row in data.get("selections") or []],
            universes={u.key: u for u in universes},
            sources=[
                Source(int(number), str(broker), str(label), bool(logged_in))
                for number, broker, label, logged_in in data.get("sources") or []
            ],
            settings=load_settings(data.get("settings") or {}),
            calendar=data.get("calendar") if isinstance(data.get("calendar"), dict) else None,
        )


def selection_row(selection: Selection) -> dict[str, Any]:
    row = asdict(selection)
    for name in ("underlyings", "universes", "accounts"):
        row[name] = list(row[name])
    return row


def row_selection(row: Mapping[str, Any]) -> Selection:
    def rule(value: Any) -> ExpiryRule:
        found = dict(value or {})
        return ExpiryRule(
            str(found.get("rule") or ExpiryRule.rule),
            int(found["count"]) if found.get("count") is not None else 1,
            int(found.get("monthly") or 0),
            int(found.get("weekly") or 0),
        )

    backup = row.get("backup")
    return Selection(
        id=None if row.get("id") is None else int(row["id"]),
        name=str(row.get("name") or ""),
        kind=str(row["kind"]),
        underlyings=tuple(str(n) for n in row.get("underlyings") or ()),
        all_underlyings=bool(row.get("all_underlyings")),
        universes=tuple(str(u) for u in row.get("universes") or ()),
        include_options=bool(row.get("include_options")),
        option_expiry=rule(row.get("option_expiry")),
        include_futures=bool(row.get("include_futures")),
        future_expiry=rule(row.get("future_expiry")),
        strikes=int(row.get("strikes") or 0),
        all_strikes=bool(row.get("all_strikes")),
        include_underlying=bool(row.get("include_underlying", True)),
        accounts=tuple(int(a) for a in row.get("accounts") or ()),
        backup=None if backup is None else int(backup),
        enabled=bool(row.get("enabled", True)),
        hot_backup=bool(row.get("hot_backup")),
    )


def universe_row(universe: Universe) -> dict[str, Any]:
    return {
        "key": universe.key,
        "name": universe.name,
        "symbols": list(universe.symbols),
        "keys": list(universe.keys),
    }


def row_universe(row: Mapping[str, Any]) -> Universe:
    return Universe(
        str(row["key"]),
        str(row.get("name") or ""),
        tuple(str(s) for s in row.get("symbols") or ()),
        tuple(str(k) for k in row.get("keys") or ()),
    )
