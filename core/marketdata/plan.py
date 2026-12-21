from __future__ import annotations

import json
import zlib
from dataclasses import dataclass, field
from typing import Any

from .ticks import CALENDAR_SEGMENT, split_key


@dataclass(frozen=True)
class BrokerToken:
    token: str
    exchange: str
    symbol: str
    lot_size: int = 0


@dataclass(frozen=True)
class PlanContract:
    name: str
    kind: str
    expiry: str
    strike: float | None = None
    expires_at: int | None = None
    contract_value: float | None = None

    def to_row(self) -> list:
        return [self.name, self.kind, self.expiry, self.strike, self.expires_at, self.contract_value]

    @classmethod
    def from_row(cls, row: list | None) -> PlanContract | None:
        if not row:
            return None
        name, kind, expiry, strike, expires_at, contract_value = row
        return cls(
            str(name),
            str(kind),
            str(expiry),
            None if strike is None else float(strike),
            None if expires_at is None else int(expires_at),
            None if contract_value is None else float(contract_value),
        )


@dataclass(frozen=True)
class PlannedInstrument:
    key: str
    symbol: str
    primary: int
    backup: int | None = None
    hot: bool = False
    tokens: dict[str, BrokerToken] = field(default_factory=dict)
    contract: PlanContract | None = None

    @property
    def segment(self) -> str:
        return CALENDAR_SEGMENT[split_key(self.key)[0]]


@dataclass(frozen=True)
class PlanAccount:
    id: int
    broker: str
    label: str


@dataclass
class StreamPlan:
    day: str
    built_at: str
    accounts: dict[int, PlanAccount] = field(default_factory=dict)
    instruments: list[PlannedInstrument] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    refresh_at: str = ""
    spots: dict[str, str] = field(default_factory=dict)

    @property
    def segments(self) -> set[str]:
        return {item.segment for item in self.instruments}

    def to_payload(self) -> dict[str, Any]:
        return {
            "ok": True,
            "day": self.day,
            "built_at": self.built_at,
            "accounts": {str(a.id): {"broker": a.broker, "label": a.label} for a in self.accounts.values()},
            "instruments": [
                [
                    i.key,
                    i.symbol,
                    i.primary,
                    i.backup,
                    1 if i.hot else 0,
                    {b: [t.token, t.exchange, t.symbol, t.lot_size] for b, t in i.tokens.items()},
                    i.contract.to_row() if i.contract is not None else None,
                ]
                for i in self.instruments
            ],
            "warnings": self.warnings,
            "errors": self.errors,
            "refresh_at": self.refresh_at,
            "spots": self.spots,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> StreamPlan:
        accounts = {
            int(k): PlanAccount(int(k), str(v["broker"]), str(v.get("label") or f"#{k}"))
            for k, v in (data.get("accounts") or {}).items()
        }
        instruments = []
        for row in data.get("instruments") or []:
            key, symbol, primary, backup, hot, tokens, *rest = row
            split_key(key)
            instruments.append(
                PlannedInstrument(
                    key=key,
                    symbol=symbol,
                    primary=int(primary),
                    backup=int(backup) if backup is not None else None,
                    hot=bool(hot),
                    tokens={
                        b: BrokerToken(str(t[0]), str(t[1]), str(t[2]), int(t[3]) if len(t) > 3 else 0)
                        for b, t in tokens.items()
                    },
                    contract=PlanContract.from_row(rest[0] if rest else None),
                )
            )
        return cls(
            day=str(data.get("day") or ""),
            built_at=str(data.get("built_at") or ""),
            accounts=accounts,
            instruments=instruments,
            warnings=list(data.get("warnings") or []),
            errors=list(data.get("errors") or []),
            refresh_at=str(data.get("refresh_at") or ""),
            spots={str(k): str(v) for k, v in (data.get("spots") or {}).items()},
        )


def pack(payload: dict[str, Any]) -> bytes:
    return zlib.compress(json.dumps(payload, separators=(",", ":"), default=str).encode(), 6)


def unpack(data: bytes) -> dict[str, Any]:
    try:
        value = json.loads(zlib.decompress(data))
    except (zlib.error, ValueError):
        return {}
    return value if isinstance(value, dict) else {}
