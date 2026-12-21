from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from brokers.shared.capabilities import OI_NO, OI_UNVERIFIED, STREAMS, StreamLimits

from ..catalog.instruments import Instrument
from .resolve import Resolved, available

KEEP_STRIKES = 5
OPTION_TYPES = ("CE", "PE")
TRIM_ROUNDS = 4


@dataclass(frozen=True)
class StreamAccount:
    id: int
    label: str
    broker: str
    logged_in: bool = True


@dataclass
class AccountLoad:
    account: StreamAccount
    limits: StreamLimits
    keys: dict[str, Instrument] = field(default_factory=dict)
    slots: int = 0
    segments: Counter = field(default_factory=Counter)
    open_interest: bool = True
    hot_backup: int = 0
    hot_instruments: int = 0

    @property
    def capacity(self) -> int:
        return self.limits.total

    @property
    def spare(self) -> int:
        return self.capacity - self.slots

    @property
    def connections(self) -> int:
        return math.ceil(self.slots / self.limits.per_connection) if self.slots else 0

    def cost(self, instrument: Instrument) -> int:
        return self.limits.slots(instrument.segment, self.open_interest)

    def can_take(self, instrument: Instrument) -> bool:
        return (
            available(instrument, self.account.broker) and self.slots + self.cost(instrument) <= self.capacity
        )

    def take(self, instrument: Instrument) -> None:
        self.keys[instrument.key] = instrument
        self.slots += self.cost(instrument)
        self.segments[instrument.segment] += 1

    def oi(self) -> dict[str, str]:
        return {seg: self.limits.oi_for(seg) for seg in sorted(self.segments) if self.limits.oi_for(seg)}

    @property
    def no_oi(self) -> list[str]:
        return [seg for seg, state in self.oi().items() if state == OI_NO]

    @property
    def oi_unverified(self) -> list[str]:
        return [seg for seg, state in self.oi().items() if state == OI_UNVERIFIED]


@dataclass
class BackupCheck:
    account_id: int
    primary_id: int | None = None
    needed: int = 0
    spare: int = 0
    unavailable: int = 0
    ok: bool = True
    logged_in: bool = True


@dataclass
class SelectionPlan:
    resolved: Resolved
    by_account: dict[int, list[str]] = field(default_factory=dict)
    shared: int = 0
    unassigned: list[str] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)
    trimmed: list[str] = field(default_factory=list)
    kept: dict[str, int] = field(default_factory=dict)
    backup: BackupCheck | None = None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def selection(self):
        return self.resolved.selection

    @property
    def deduplicated(self) -> int:
        return self.resolved.duplicates + self.shared


@dataclass
class AlwaysOnPlan:
    instruments: list[Instrument] = field(default_factory=list)
    by_key: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def missing(self) -> list[Instrument]:
        return [i for i in self.instruments if i.key not in self.by_key]


@dataclass
class Plan:
    selections: list[SelectionPlan]
    accounts: dict[int, AccountLoad]
    always_on: AlwaysOnPlan = field(default_factory=AlwaysOnPlan)

    @property
    def listed(self) -> int:
        return len(self.always_on.instruments) + sum(s.resolved.listed for s in self.selections)

    @property
    def streamed(self) -> int:
        return sum(len(load.keys) for load in self.accounts.values())

    @property
    def deduplicated(self) -> int:
        return sum(s.deduplicated for s in self.selections)

    def assignments(self) -> dict[int, list[str]]:
        return {account_id: list(load.keys) for account_id, load in self.accounts.items() if load.keys}


def plan(
    resolved: Sequence[Resolved],
    accounts: Mapping[int, StreamAccount],
    limits: Mapping[str, StreamLimits] = STREAMS,
    open_interest: bool = True,
    always_on: Sequence[Instrument] = (),
    single_source: bool = False,
) -> Plan:
    loads = {
        aid: AccountLoad(acct, limits[acct.broker], open_interest=open_interest)
        for aid, acct in accounts.items()
        if acct.broker in limits
    }
    result = Plan([], loads, _always_on(always_on, resolved, loads))
    owners = dict(result.always_on.by_key) if single_source else None
    for item in resolved:
        step = SelectionPlan(item)
        result.selections.append(step)
        if not item.selection.enabled:
            continue
        _assign(step, loads, owners)
        if owners is not None:
            for account_id, keys in step.by_account.items():
                owners.update(dict.fromkeys(keys, account_id))
    _check_backups(result, single_source)
    return result


def listed_by(step: SelectionPlan, loads: Mapping[int, AccountLoad], keys: Sequence[str]) -> dict[int, int]:
    instruments = step.resolved.instruments
    return {
        account_id: sum(1 for key in keys if available(instruments[key], load.account.broker))
        for account_id, load in loads.items()
    }


@dataclass
class Unlisted:
    name: str
    expiry: date | None
    kind: str
    count: int = 0
    low: Decimal | None = None
    high: Decimal | None = None
    nearest: int | None = None


def unlisted(step: SelectionPlan) -> list[Unlisted]:
    resolved = step.resolved
    instruments = resolved.instruments
    priced = {
        (under.name, expiry.expiry)
        for under in resolved.underlyings
        for expiry in under.expiries
        if expiry.atm is not None and not expiry.estimated
    }
    distance = _distances(resolved) if step.unavailable else {}
    groups: dict[tuple[str, date | None, str], Unlisted] = {}
    for key in step.unavailable:
        instrument = instruments[key]
        kind = instrument.instrument_type
        kind = "options" if kind in OPTION_TYPES else "futures" if kind == "FUT" else "other"
        found = groups.get((instrument.name, instrument.expiry, kind))
        if found is None:
            found = groups[(instrument.name, instrument.expiry, kind)] = Unlisted(
                instrument.name, instrument.expiry, kind
            )
        found.count += 1
        strike = instrument.strike
        if kind == "options" and strike is not None:
            found.low = strike if found.low is None else min(found.low, strike)
            found.high = strike if found.high is None else max(found.high, strike)
        far = distance.get(key)
        if far is not None and (instrument.name, instrument.expiry) in priced:
            found.nearest = far if found.nearest is None else min(found.nearest, far)
    return sorted(groups.values(), key=lambda g: (g.name, g.expiry or date.max, g.kind))


def always_on_accounts(resolved: Sequence[Resolved], loads: Mapping[int, AccountLoad]) -> list[int]:
    chosen: list[int] = []
    for item in resolved:
        if item.selection.enabled:
            chosen.extend(a for a in item.selection.accounts if a in loads and a not in chosen)
    if chosen:
        return sorted(chosen, key=lambda a: not loads[a].account.logged_in)
    logged_in = sorted(a for a, load in loads.items() if load.account.logged_in)
    return logged_in[:1]


def _always_on(
    instruments: Sequence[Instrument], resolved: Sequence[Resolved], loads: dict[int, AccountLoad]
) -> AlwaysOnPlan:
    out = AlwaysOnPlan(list({i.key: i for i in instruments}.values()))
    if not out.instruments:
        return out
    order = always_on_accounts(resolved, loads)
    for instrument in out.instruments:
        target = next((a for a in order if loads[a].can_take(instrument)), None)
        if target is not None:
            loads[target].take(instrument)
            out.by_key[instrument.key] = target
    missing = out.missing
    if missing:
        names = ", ".join(i.display_name or i.symbol for i in missing)
        if not order:
            reason = "no account is logged in"
        else:
            reason = "no streaming account lists them or has room"
        out.warnings.append(f"Always-on instruments not streamed ({names}): {reason}.")
    return out


def _assign(step: SelectionPlan, loads: dict[int, AccountLoad], owners: dict[str, int] | None = None) -> None:
    selection = step.selection
    assigned = []
    for account_id in selection.accounts:
        if account_id in loads:
            assigned.append(account_id)
        else:
            step.errors.append(f"Account #{account_id} no longer exists; choose another one.")
    if not assigned:
        if not step.errors:
            step.errors.append("Choose at least one account to stream from.")
        step.unassigned = list(step.resolved.keys)
        return
    for account_id in assigned:
        account = loads[account_id].account
        if not account.logged_in:
            step.warnings.append(f"{account.label} isn't logged in, so it can't stream until it is.")
    for account_id in assigned:
        step.by_account[account_id] = []
    todo = []
    for key in step.resolved.keys:
        holder = (
            owners.get(key)
            if owners is not None
            else next((a for a in assigned if key in loads[a].keys), None)
        )
        if holder is None:
            todo.append(key)
        else:
            step.by_account.setdefault(holder, []).append(key)
            step.shared += 1
    distance = _distances(step.resolved)
    todo = _trim(step, todo, assigned, loads, distance, _overflow(step, todo, assigned, loads))
    for attempt in range(TRIM_ROUNDS + 1):
        saved = {a: _snapshot(loads[a]) for a in assigned}
        before = {a: len(keys) for a, keys in step.by_account.items()}
        _split(step, todo, assigned, loads)
        if not step.unassigned or attempt == TRIM_ROUNDS:
            break
        extra = sum(_cost(step.resolved.instruments[k], assigned, loads) for k in step.unassigned)
        remaining = _trim(step, todo, assigned, loads, distance, extra)
        if remaining is todo:
            break
        for a in assigned:
            _restore(loads[a], saved[a])
            del step.by_account[a][before[a] :]
        step.unassigned, step.unavailable = [], []
        todo = remaining
    _report(step, assigned, loads, distance)


def _snapshot(load: AccountLoad) -> tuple[dict[str, Instrument], int, Counter]:
    return dict(load.keys), load.slots, Counter(load.segments)


def _restore(load: AccountLoad, saved: tuple[dict[str, Instrument], int, Counter]) -> None:
    load.keys, load.slots, load.segments = dict(saved[0]), saved[1], Counter(saved[2])


def _distances(resolved: Resolved) -> dict[str, int]:
    atm: dict[tuple[str, date], Decimal | None] = {}
    for under in resolved.underlyings:
        for expiry in under.expiries:
            atm[(under.name, expiry.expiry)] = expiry.atm
    ladders: dict[tuple[str, date], set[Decimal]] = {}
    for instrument in resolved.instruments.values():
        if instrument.instrument_type in OPTION_TYPES and instrument.expiry and instrument.strike is not None:
            ladders.setdefault((instrument.name, instrument.expiry), set()).add(instrument.strike)
    positions: dict[tuple[str, date], tuple[dict[Decimal, int], int]] = {}
    for chain, strikes in ladders.items():
        ladder = sorted(strikes)
        center = atm.get(chain)
        middle = (
            min(range(len(ladder)), key=lambda i: abs(ladder[i] - center))
            if center is not None
            else len(ladder) // 2
        )
        positions[chain] = ({strike: i for i, strike in enumerate(ladder)}, middle)
    out: dict[str, int] = {}
    for key, instrument in resolved.instruments.items():
        chain = (instrument.name, instrument.expiry)
        if (
            instrument.instrument_type in OPTION_TYPES
            and chain in positions
            and instrument.strike is not None
        ):
            index, middle = positions[chain]
            out[key] = abs(index[instrument.strike] - middle)
    return out


def _cost(instrument: Instrument, assigned: list[int], loads: dict[int, AccountLoad]) -> int:
    return min(
        (loads[a].cost(instrument) for a in assigned if available(instrument, loads[a].account.broker)),
        default=0,
    )


def _overflow(
    step: SelectionPlan, todo: list[str], assigned: list[int], loads: dict[int, AccountLoad]
) -> int:
    room = sum(max(0, loads[a].spare) for a in assigned)
    need = sum(_cost(step.resolved.instruments[k], assigned, loads) for k in todo)
    return max(0, need - room)


def _trim(
    step: SelectionPlan,
    todo: list[str],
    assigned: list[int],
    loads: dict[int, AccountLoad],
    distance: Mapping[str, int],
    count: int,
) -> list[str]:
    if count <= 0:
        return todo
    far = sorted((k for k in todo if distance.get(k, 0) > KEEP_STRIKES), key=lambda k: -distance[k])
    dropped = set()
    edge = 0
    for key in far:
        if count <= 0 and distance[key] < edge:
            break
        cost = _cost(step.resolved.instruments[key], assigned, loads)
        if cost:
            dropped.add(key)
            edge = distance[key]
            count -= cost
    if not dropped:
        return todo
    step.trimmed.extend(k for k in todo if k in dropped)
    return [k for k in todo if k not in dropped]


def _report(
    step: SelectionPlan, assigned: list[int], loads: dict[int, AccountLoad], distance: Mapping[str, int]
) -> None:
    instruments = step.resolved.instruments
    if step.trimmed:
        kept: dict[str, int] = {}
        for keys in step.by_account.values():
            for key in keys:
                if key in distance:
                    name = instruments[key].name
                    kept[name] = max(kept.get(name, 0), distance[key])
        trimmed_names = {instruments[k].name for k in step.trimmed}
        step.kept = {name: kept.get(name, 0) for name in sorted(trimmed_names)}
        windows = ", ".join(f"{name} ATM ±{width}" for name, width in step.kept.items())
        step.warnings.append(
            f"{len(step.trimmed)} far strikes are left out to stay within the accounts' limits ({windows} kept)."
        )
    if step.unassigned:
        step.errors.append(
            f"{len(step.unassigned)} instrument(s) don't fit: the chosen accounts are at capacity, even with only "
            f"ATM ±{KEEP_STRIKES} strikes. Add an account or stream fewer instruments."
        )
    if step.unavailable:
        brokers = sorted({loads[a].account.broker for a in assigned})
        sample = ", ".join(instruments[k].symbol for k in step.unavailable[:5])
        step.warnings.append(
            f"{len(step.unavailable)} instrument(s) aren't listed at {', '.join(brokers)} and are left out "
            f"(e.g. {sample})."
        )


def _split(step: SelectionPlan, todo: list[str], assigned: list[int], loads: dict[int, AccountLoad]) -> None:
    instruments = step.resolved.instruments
    eligible = {k: [a for a in assigned if available(instruments[k], loads[a].account.broker)] for k in todo}
    quota = math.ceil(len(todo) / len(assigned))
    taken = Counter()
    for key in sorted(todo, key=lambda k: len(eligible[k])):
        instrument = instruments[key]
        room = [a for a in eligible[key] if loads[a].cost(instrument) <= loads[a].spare]
        if not room:
            (step.unassigned if eligible[key] else step.unavailable).append(key)
            continue
        target = next((a for a in room if taken[a] < quota), room[0])
        loads[target].take(instrument)
        taken[target] += 1
        step.by_account[target].append(key)


def _check_backups(result: Plan, single_source: bool = False) -> None:
    loads = result.accounts
    moved: dict[tuple[int, int], dict[str, Instrument]] = {}
    hot: dict[int, dict[str, Instrument]] = {}
    seen = set(result.always_on.by_key)
    for step in result.selections:
        backup = step.selection.backup
        if not step.selection.enabled:
            continue
        if backup is not None and backup not in loads:
            step.errors.append(f"The backup account #{backup} no longer exists; choose another one.")
        for primary, keys in step.by_account.items():
            bucket = moved.setdefault((backup, primary), {}) if backup in loads else None
            for key in keys:
                if single_source:
                    if key in seen:
                        continue
                    seen.add(key)
                if bucket is not None:
                    bucket[key] = step.resolved.instruments[key]
                    if step.selection.hot_backup:
                        hot.setdefault(backup, {})[key] = step.resolved.instruments[key]
    reserved: dict[int, int] = {}
    for backup, instruments in hot.items():
        load = loads[backup]
        standing = [
            i for k, i in instruments.items() if k not in load.keys and available(i, load.account.broker)
        ]
        reserved[backup] = sum(load.cost(i) for i in standing)
        load.hot_backup = reserved[backup]
        load.hot_instruments = len(standing)
    checks: dict[tuple[int, int], BackupCheck] = {}
    for (backup, primary), instruments in moved.items():
        load = loads[backup]
        always = hot.get(backup, {})
        extra = [i for k, i in instruments.items() if k not in load.keys]
        fits = [i for i in extra if available(i, load.account.broker)]
        needed = reserved.get(backup, 0) + sum(load.cost(i) for i in fits if i.key not in always)
        checks[(backup, primary)] = BackupCheck(
            account_id=backup,
            primary_id=primary,
            needed=needed,
            spare=load.spare,
            unavailable=len(extra) - len(fits),
            ok=needed <= load.spare,
            logged_in=load.account.logged_in,
        )
    for step in result.selections:
        backup = step.selection.backup
        if backup is None or backup not in loads or not step.selection.enabled:
            continue
        candidates = [checks[(backup, p)] for p in step.by_account if (backup, p) in checks]
        if not candidates:
            step.backup = BackupCheck(
                backup, spare=loads[backup].spare, logged_in=loads[backup].account.logged_in
            )
            continue
        worst = max(candidates, key=lambda c: (not c.ok, c.needed))
        unavailable = {
            key
            for candidate in candidates
            for key, instrument in moved[backup, candidate.primary_id].items()
            if key not in loads[backup].keys and not available(instrument, loads[backup].account.broker)
        }
        step.backup = worst = replace(worst, unavailable=len(unavailable))
        label = loads[backup].account.label
        if not worst.ok:
            primary = loads[worst.primary_id].account.label if worst.primary_id in loads else "a primary"
            step.warnings.append(
                f"Backup {label} has room for {worst.spare} more but would need {worst.needed} if "
                f"{primary} dropped."
            )
        if worst.unavailable:
            step.warnings.append(
                f"{worst.unavailable} instrument(s) can't move to backup {label}: its broker doesn't list them."
            )
        if not worst.logged_in:
            step.warnings.append(f"Backup {label} isn't logged in.")
