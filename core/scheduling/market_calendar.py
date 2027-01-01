from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
NEW_YORK = ZoneInfo("America/New_York")

NSE_EQ = "NSE_EQ"
NSE_FO = "NSE_FO"
BSE_FO = "BSE_FO"
BSE_EQ = "BSE_EQ"
MCX_FO = "MCX_FO"
DELTA_FO = "DELTA_FO"
SEGMENTS = (NSE_EQ, NSE_FO, BSE_FO, MCX_FO, BSE_EQ)
SHOWN_SEGMENTS = (NSE_EQ, NSE_FO, BSE_FO, MCX_FO)
TRADED_SEGMENTS = (NSE_EQ, NSE_FO, BSE_FO, MCX_FO)
SEGMENT_NAMES = {
    NSE_EQ: "NSE cash",
    NSE_FO: "NSE F&O",
    BSE_FO: "BSE F&O",
    MCX_FO: "MCX",
    BSE_EQ: "BSE cash",
    DELTA_FO: "Delta Exchange",
}
VOLRIX_SEGMENTS: dict[str, tuple[str, frozenset[str]]] = {
    NSE_EQ: ("NSE", frozenset({"EQUITY"})),
    NSE_FO: ("NSE", frozenset({"INDEX_DERIVATIVES", "STOCK_DERIVATIVES"})),
    BSE_FO: ("BSE", frozenset({"INDEX_DERIVATIVES", "STOCK_DERIVATIVES"})),
    BSE_EQ: ("BSE", frozenset({"EQUITY"})),
    MCX_FO: ("MCX", frozenset({"COMMODITY_DERIVATIVES"})),
}
EXCHANGE_CASH = {"NSE": NSE_EQ, "BSE": BSE_EQ}
FOLLOWS = {BSE_EQ: NSE_EQ}

WEEKDAYS = frozenset(range(5))
ALL_WEEK = frozenset({DELTA_FO})
END_OF_DAY = time.max
MIDNIGHT = "24:00"
SNAPSHOT_DAYS = 60
SEARCH_DAYS = 400
MAX_SESSIONS = 4
MCX_CLOSE_US_DST = time(23, 30)
MCX_CLOSE_US_STANDARD = time(23, 55)

DEFAULT = "default"
VOLRIX = "volrix"
OVERRIDE = "override"

CLOSE = "close"
OPEN = "open"
HOURS = "hours"
ACTIONS = (CLOSE, OPEN, HOURS)

HOLIDAY = "holiday"
SPECIAL_SESSION = "special_session"

HHMM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
TITLE_PREFIX = re.compile(r"^(NSE|BSE|MCX)\s*:\s*", re.IGNORECASE)


class InvalidHours(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field
        self.message = message


def parse_hhmm(value: str | time | None, field: str = "time") -> time:
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0, tzinfo=None)
    text = str(value or "").strip()
    if len(text) == 4 and text[1] == ":":
        text = "0" + text
    match = HHMM.fullmatch(text)
    if not match:
        raise InvalidHours(field, "Use a 24-hour time like 09:15.")
    return time(int(match.group(1)), int(match.group(2)))


def parse_end(value: str | time | None, field: str = "end") -> time:
    return END_OF_DAY if value == MIDNIGHT or value == END_OF_DAY else parse_hhmm(value, field)


def hhmm(value: time | None) -> str | None:
    if value is None:
        return None
    return MIDNIGHT if value == END_OF_DAY else value.strftime("%H:%M")


def us_dst(day: date) -> bool:
    return bool(datetime.combine(day, time(12), NEW_YORK).dst())


def mcx_close(day: date) -> time:
    return MCX_CLOSE_US_DST if us_dst(day) else MCX_CLOSE_US_STANDARD


def ist_now() -> datetime:
    return datetime.now(IST)


def ist_today(now: datetime | None = None) -> date:
    return (now or ist_now()).astimezone(IST).date()


def clean_title(title: str) -> str:
    text = TITLE_PREFIX.sub("", (title or "").strip()).strip()
    if text.isupper():
        text = " ".join(word.capitalize() for word in text.split())
    return text or "Market holiday"


@dataclass(frozen=True)
class Session:
    start: time
    end: time
    name: str = "session"

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "start": hhmm(self.start), "end": hhmm(self.end)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], name: str = "session") -> Session:
        return cls(
            parse_hhmm(data.get("start"), "start"),
            parse_end(data.get("end"), "end"),
            str(data.get("name") or name),
        )

    def contains(self, moment: time) -> bool:
        return self.start <= moment < self.end or (self.end == END_OF_DAY and moment == END_OF_DAY)


def session_end(day: date, session: Session) -> datetime:
    if session.end == END_OF_DAY:
        return datetime.combine(day + timedelta(days=1), time(0), IST)
    return datetime.combine(day, session.end, IST)


@dataclass(frozen=True)
class SessionTemplate:
    name: str
    start: time
    end: time | None = None

    def on(self, day: date) -> Session:
        return Session(self.start, self.end or mcx_close(day), self.name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "start": hhmm(self.start),
            "end": hhmm(self.end),
            "auto_close": self.end is None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], name: str = "session") -> SessionTemplate:
        auto = bool(data.get("auto_close")) or data.get("end") in (None, "")
        return cls(
            str(data.get("name") or name),
            parse_hhmm(data.get("start"), "start"),
            None if auto else parse_end(data.get("end"), "end"),
        )


@dataclass(frozen=True)
class SegmentHours:
    segment: str
    sessions: tuple[SessionTemplate, ...]
    pre_open: Session | None = None

    def sessions_on(self, day: date) -> tuple[Session, ...]:
        return tuple(template.on(day) for template in self.sessions)

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment": self.segment,
            "pre_open": None if self.pre_open is None else self.pre_open.to_dict(),
            "sessions": [template.to_dict() for template in self.sessions],
        }

    @classmethod
    def from_dict(cls, segment: str, data: Mapping[str, Any]) -> SegmentHours:
        pre = data.get("pre_open")
        return cls(
            segment,
            tuple(
                SessionTemplate.from_dict(item, "session")
                for item in data.get("sessions") or []
                if isinstance(item, Mapping)
            ),
            Session.from_dict(pre, "pre_open") if isinstance(pre, Mapping) else None,
        )


def _t(text: str) -> time:
    return parse_hhmm(text)


DEFAULT_HOURS: dict[str, SegmentHours] = {
    NSE_EQ: SegmentHours(
        NSE_EQ,
        (SessionTemplate("session", _t("09:15"), _t("15:30")),),
        Session(_t("09:00"), _t("09:08"), "pre_open"),
    ),
    NSE_FO: SegmentHours(NSE_FO, (SessionTemplate("session", _t("09:15"), _t("15:45")),)),
    BSE_FO: SegmentHours(BSE_FO, (SessionTemplate("session", _t("09:15"), _t("15:45")),)),
    BSE_EQ: SegmentHours(
        BSE_EQ,
        (SessionTemplate("session", _t("09:15"), _t("15:30")),),
        Session(_t("09:00"), _t("09:08"), "pre_open"),
    ),
    MCX_FO: SegmentHours(
        MCX_FO,
        (SessionTemplate("morning", _t("09:00"), _t("17:00")), SessionTemplate("evening", _t("17:00"), None)),
    ),
    DELTA_FO: SegmentHours(DELTA_FO, (SessionTemplate("session", _t("00:00"), END_OF_DAY),)),
}


def check_hours(hours: SegmentHours) -> SegmentHours:
    segment = hours.segment
    if segment not in SEGMENTS and segment not in DEFAULT_HOURS:
        raise InvalidHours(segment, f"Unknown segment {segment}.")
    if not hours.sessions:
        raise InvalidHours(segment, "Add at least one session.")
    if len(hours.sessions) > MAX_SESSIONS:
        raise InvalidHours(segment, f"Use at most {MAX_SESSIONS} sessions.")
    previous_end: time | None = None
    for index, template in enumerate(hours.sessions):
        label = template.name.replace("_", " ").capitalize()
        if template.end is None and (segment != MCX_FO or index != len(hours.sessions) - 1):
            raise InvalidHours(segment, "Only MCX's last session can close at the MCX closing time.")
        end = template.end or MCX_CLOSE_US_DST
        if template.start >= end:
            raise InvalidHours(segment, f"{label}: the start must be before the end.")
        if previous_end is not None and template.start < previous_end:
            raise InvalidHours(segment, f"{label}: sessions must be in order and must not overlap.")
        previous_end = end
    if hours.pre_open is not None:
        if hours.pre_open.start >= hours.pre_open.end:
            raise InvalidHours(segment, "Pre-open: the start must be before the end.")
        if hours.pre_open.end > hours.sessions[0].start:
            raise InvalidHours(segment, "Pre-open must end before the first session starts.")
    return hours


def check_sessions(sessions: Iterable[Session], field: str = "sessions") -> tuple[Session, ...]:
    items = tuple(sessions)
    if not items:
        raise InvalidHours(field, "Add at least one session.")
    if len(items) > MAX_SESSIONS:
        raise InvalidHours(field, f"Use at most {MAX_SESSIONS} sessions.")
    previous: Session | None = None
    for item in items:
        if item.start >= item.end:
            raise InvalidHours(
                field, f"{hhmm(item.start)}–{hhmm(item.end)}: the start must be before the end."
            )
        if previous is not None and item.start < previous.end:
            raise InvalidHours(field, "Sessions must be in order and must not overlap.")
        previous = item
    return items


def volrix_segments(markets: Iterable[str], segments: Iterable[str]) -> frozenset[str]:
    markets = {str(m).upper() for m in markets or ()}
    names = {str(s).upper() for s in segments or ()}
    return frozenset(
        ours for ours, (market, theirs) in VOLRIX_SEGMENTS.items() if market in markets and names & theirs
    )


def _flag(value: Any) -> str | None:
    text = str(value).strip().lower() if value is not None else ""
    return text if text in ("open", "closed") else None


def _date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class Event:
    id: str
    kind: str
    title: str
    start: date
    end: date
    segments: frozenset[str]
    full_day_closed: bool = True
    morning: str | None = None
    evening: str | None = None
    special: bool = False
    times_confirmed: bool = False
    starts_at: datetime | None = None

    def covers(self, day: date) -> bool:
        return self.start <= day <= self.end

    @property
    def is_special(self) -> bool:
        return self.kind == SPECIAL_SESSION or self.special

    @classmethod
    def from_volrix(cls, raw: Mapping[str, Any]) -> Event | None:
        if str(raw.get("status") or "confirmed").lower() in ("cancelled", "canceled", "withdrawn"):
            return None
        kind = str(raw.get("event_type") or "")
        if kind not in (HOLIDAY, SPECIAL_SESSION):
            return None
        segments = volrix_segments(raw.get("markets") or (), raw.get("segments") or ())
        start = _date(raw.get("start_date"))
        if not segments or start is None:
            return None
        end = _date(raw.get("end_date")) or start
        meta = raw.get("metadata") if isinstance(raw.get("metadata"), Mapping) else {}
        starts_at = None
        if raw.get("starts_at"):
            try:
                starts_at = datetime.fromisoformat(str(raw["starts_at"]).replace("Z", "+00:00"))
                if starts_at.tzinfo is None:
                    starts_at = starts_at.replace(tzinfo=IST)
            except ValueError:
                starts_at = None
        return cls(
            id=str(raw.get("id") or ""),
            kind=kind,
            title=clean_title(str(raw.get("title") or "")),
            start=start,
            end=max(end, start),
            segments=segments,
            full_day_closed=bool(meta.get("full_day_closed", kind == HOLIDAY)),
            morning=_flag(meta.get("morning_session")),
            evening=_flag(meta.get("evening_session")),
            special=bool(meta.get("special_session")) or kind == SPECIAL_SESSION,
            times_confirmed=bool(meta.get("session_times_confirmed")),
            starts_at=starts_at,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "segments": sorted(self.segments),
            "full_day_closed": self.full_day_closed,
            "morning": self.morning,
            "evening": self.evening,
            "special": self.special,
            "times_confirmed": self.times_confirmed,
            "starts_at": self.starts_at.isoformat() if self.starts_at else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Event:
        return cls(
            id=str(data.get("id") or ""),
            kind=str(data["kind"]),
            title=str(data.get("title") or ""),
            start=date.fromisoformat(str(data["start"])),
            end=date.fromisoformat(str(data.get("end") or data["start"])),
            segments=frozenset(data.get("segments") or ()),
            full_day_closed=bool(data.get("full_day_closed")),
            morning=_flag(data.get("morning")),
            evening=_flag(data.get("evening")),
            special=bool(data.get("special")),
            times_confirmed=bool(data.get("times_confirmed")),
            starts_at=datetime.fromisoformat(data["starts_at"]) if data.get("starts_at") else None,
        )


@dataclass(frozen=True)
class Override:
    id: int
    day: date
    segments: tuple[str, ...]
    action: str
    reason: str
    sessions: tuple[Session, ...] = ()
    created_by: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "date": self.day.isoformat(),
            "segments": list(self.segments),
            "action": self.action,
            "sessions": [{"start": hhmm(s.start), "end": hhmm(s.end)} for s in self.sessions],
            "reason": self.reason,
            "created_by": self.created_by,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Override:
        return cls(
            id=int(data.get("id") or 0),
            day=date.fromisoformat(str(data["date"])),
            segments=tuple(data.get("segments") or ()),
            action=str(data["action"]),
            reason=str(data.get("reason") or ""),
            sessions=tuple(Session.from_dict(s) for s in data.get("sessions") or ()),
            created_by=str(data.get("created_by") or ""),
            created_at=datetime.fromisoformat(data["created_at"]) if data.get("created_at") else None,
            updated_at=datetime.fromisoformat(data["updated_at"]) if data.get("updated_at") else None,
        )


@dataclass(frozen=True)
class Day:
    segment: str
    date: date
    open: bool
    sessions: tuple[Session, ...] = ()
    pre_open: Session | None = None
    source: str = DEFAULT
    titles: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    specials: tuple[str, ...] = ()
    override: Override | None = None

    @property
    def closed_all_day(self) -> bool:
        return not self.open

    @property
    def special(self) -> bool:
        return bool(self.specials)

    @property
    def title(self) -> str:
        return ", ".join(self.titles)

    def session_at(self, moment: time) -> Session | None:
        return next((s for s in self.sessions if s.contains(moment)), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment": self.segment,
            "date": self.date.isoformat(),
            "open": self.open,
            "sessions": [s.to_dict() for s in self.sessions],
            "pre_open": None if self.pre_open is None else self.pre_open.to_dict(),
            "source": self.source,
            "titles": list(self.titles),
            "notes": list(self.notes),
            "specials": list(self.specials),
            "override": None if self.override is None else self.override.to_dict(),
        }


@dataclass(frozen=True)
class TradingDay:
    date: date
    days: tuple[Day, ...]

    @property
    def segments(self) -> tuple[str, ...]:
        return tuple(d.segment for d in self.days)

    @property
    def source(self) -> str:
        sources = {d.source for d in self.days}
        return OVERRIDE if OVERRIDE in sources else VOLRIX if VOLRIX in sources else DEFAULT

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date.isoformat(),
            "source": self.source,
            "segments": {d.segment: d.to_dict() for d in self.days},
        }


def _unique(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(item for item in items if item))


@dataclass
class Calendar:
    hours: dict[str, SegmentHours] = field(default_factory=dict)
    events: list[Event] = field(default_factory=list)
    overrides: list[Override] = field(default_factory=list)
    start: date | None = None
    end: date | None = None
    synced_at: datetime | None = None

    def __post_init__(self) -> None:
        self.hours = {**DEFAULT_HOURS, **(self.hours or {})}
        self._events: dict[tuple[str, date], list[Event]] = {}
        for event in self.events:
            span = (event.end - event.start).days
            for offset in range(min(span, 366) + 1):
                day = event.start + timedelta(days=offset)
                for segment in event.segments:
                    self._events.setdefault((segment, day), []).append(event)
        self._overrides: dict[tuple[str, date], Override] = {}
        for override in sorted(
            self.overrides, key=lambda o: (o.updated_at or datetime.min.replace(tzinfo=IST), o.id)
        ):
            for segment in override.segments:
                self._overrides[(segment, override.day)] = override

    def events_on(self, segment: str, day: date) -> list[Event]:
        return list(self._events.get((segment, day), ()))

    def override_on(self, segment: str, day: date) -> Override | None:
        own = self._overrides.get((segment, day))
        return own or self._overrides.get((FOLLOWS.get(segment, segment), day))

    def regular(self, segment: str, day: date) -> Day:
        hours = self.hours[segment]
        if day.weekday() in WEEKDAYS or segment in ALL_WEEK:
            return Day(segment, day, True, hours.sessions_on(day), hours.pre_open)
        return Day(segment, day, False, notes=("Weekend",))

    def _holidays(self, segment: str, day: date, holidays: list[Event]) -> Day:
        hours = self.hours[segment]
        base = self.regular(segment, day)
        if any(e.full_day_closed for e in holidays):
            return Day(segment, day, False, (), None, VOLRIX, _unique(e.title for e in holidays))
        kept = []
        for template in hours.sessions:
            flags = [e.evening if template.name == "evening" else e.morning for e in holidays]
            if all(flag == "open" for flag in flags):
                kept.append(template)
        sessions = tuple(template.on(day) for template in kept) if base.open else ()
        pre_open = base.pre_open if kept and kept[0] is hours.sessions[0] else None
        notes = ()
        if sessions and len(sessions) < len(hours.sessions):
            notes = (" and ".join(s.name.capitalize() for s in sessions) + " session only",)
        return Day(
            segment,
            day,
            bool(sessions),
            sessions,
            pre_open if sessions else None,
            VOLRIX,
            _unique(e.title for e in holidays),
            notes,
        )

    def _calendar_day(self, segment: str, day: date) -> Day:
        events = self.events_on(segment, day)
        holidays = [e for e in events if not e.is_special]
        specials = [e for e in events if e.is_special]
        resolved = self._holidays(segment, day, holidays) if holidays else self.regular(segment, day)
        if not specials:
            return resolved
        names = _unique(e.title for e in specials)
        if resolved.open and not holidays:
            return Day(segment, day, False, source=VOLRIX, titles=names, specials=names)
        return replace(resolved, specials=names)

    def day(self, segment: str, day: date) -> Day:
        if segment not in self.hours:
            raise KeyError(f"Unknown segment {segment}")
        resolved = self._calendar_day(segment, day)
        override = self.override_on(segment, day)
        if override is None:
            return resolved
        hours = self.hours[segment]
        if override.action == CLOSE:
            sessions, pre_open = (), None
        elif override.action == OPEN:
            sessions, pre_open = hours.sessions_on(day), hours.pre_open
        else:
            sessions, pre_open = override.sessions, None
        return Day(
            segment,
            day,
            bool(sessions),
            sessions,
            pre_open,
            OVERRIDE,
            resolved.titles,
            (override.reason,),
            resolved.specials,
            override,
        )

    def days(self, segment: str, start: date, count: int) -> list[Day]:
        return [self.day(segment, start + timedelta(days=offset)) for offset in range(count)]

    def is_open(self, segment: str, at: datetime) -> bool:
        local = at.astimezone(IST)
        return self.day(segment, local.date()).session_at(local.time()) is not None

    def next_open(self, segment: str, after: datetime, horizon: int = SEARCH_DAYS) -> datetime | None:
        local = after.astimezone(IST)
        for offset in range(horizon + 1):
            day = local.date() + timedelta(days=offset)
            for session in self.day(segment, day).sessions:
                start = datetime.combine(day, session.start, IST)
                if start >= local:
                    return start
        return None

    def next_close(self, segment: str, after: datetime) -> datetime | None:
        local = after.astimezone(IST)
        session = self.day(segment, local.date()).session_at(local.time())
        return None if session is None else session_end(local.date(), session)

    def trading_day(self, segment: str, day: date, horizon: int = SEARCH_DAYS) -> date:
        for offset in range(horizon + 1):
            candidate = day + timedelta(days=offset)
            if self.day(segment, candidate).open:
                return candidate
        return day

    def session_date(self, segment: str, at: datetime) -> date:
        local = at.astimezone(IST)
        today = self.day(segment, local.date())
        if today.open and (local.time() < today.sessions[-1].end or today.sessions[-1].end == END_OF_DAY):
            return local.date()
        return self.trading_day(segment, local.date() + timedelta(days=1))

    def trading_day_on(self, segments: Iterable[str], day: date) -> TradingDay | None:
        open_days = tuple(d for d in (self.day(s, day) for s in segments if s in self.hours) if d.open)
        return TradingDay(day, open_days) if open_days else None

    def iter_trading_days(self, segments: Iterable[str], start: date, end: date) -> Iterator[TradingDay]:
        wanted = tuple(segments)
        for offset in range((end - start).days + 1):
            found = self.trading_day_on(wanted, start + timedelta(days=offset))
            if found is not None:
                yield found

    def trading_days(self, segments: Iterable[str], start: date, end: date) -> list[TradingDay]:
        return list(self.iter_trading_days(segments, start, end))

    def trades_on(self, segments: Iterable[str], day: date) -> bool:
        return self.trading_day_on(segments, day) is not None

    def market_closed(self, segments: Iterable[str], day: date) -> tuple[str, ...] | None:
        wanted = [s for s in segments if s in self.hours]
        if not wanted:
            return None
        resolved = [self.day(s, day) for s in wanted]
        if any(item.open for item in resolved) or all(item.source == DEFAULT for item in resolved):
            return None
        return self.closed_titles(wanted, day) or ("holiday",)

    def closed_titles(self, segments: Iterable[str], day: date) -> tuple[str, ...]:
        titles: list[str] = []
        for segment in segments:
            resolved = self.day(segment, day)
            titles.extend(resolved.titles)
            if resolved.source == OVERRIDE and resolved.override:
                titles.append(resolved.override.reason)
            if not resolved.titles and resolved.source != OVERRIDE:
                titles.extend(resolved.notes)
        return _unique(titles)

    def snapshot(self, start: date, end: date) -> dict[str, Any]:
        events = [
            e.to_dict()
            for e in sorted(self.events, key=lambda e: (e.start, e.id))
            if e.end >= start and e.start <= end
        ]
        overrides = [
            o.to_dict() for o in sorted(self.overrides, key=lambda o: (o.day, o.id)) if start <= o.day <= end
        ]
        body = {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "hours": {segment: hours.to_dict() for segment, hours in sorted(self.hours.items())},
            "events": events,
            "overrides": overrides,
            "synced_at": self.synced_at.isoformat() if self.synced_at else None,
        }
        text = json.dumps(body, sort_keys=True, separators=(",", ":"))
        return {**body, "revision": hashlib.sha256(text.encode()).hexdigest()[:16]}

    @classmethod
    def from_snapshot(cls, data: Mapping[str, Any]) -> Calendar:
        hours = {}
        for segment, item in (data.get("hours") or {}).items():
            if segment in DEFAULT_HOURS and isinstance(item, Mapping):
                try:
                    hours[segment] = check_hours(SegmentHours.from_dict(segment, item))
                except InvalidHours:
                    continue
        synced = data.get("synced_at")
        return cls(
            hours=hours,
            events=[Event.from_dict(e) for e in data.get("events") or ()],
            overrides=[Override.from_dict(o) for o in data.get("overrides") or ()],
            start=_date(data.get("start")),
            end=_date(data.get("end")),
            synced_at=datetime.fromisoformat(synced) if synced else None,
        )


def snapshot_window(today: date) -> tuple[date, date]:
    return today - timedelta(days=1), today + timedelta(days=SNAPSHOT_DAYS)
