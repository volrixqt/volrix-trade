"use client";

import { useMemo, useState, type FormEvent } from "react";

import {
  ApiError,
  api,
  toApiError,
  type CalendarSource,
  type CalendarSync,
  type ClosedDay,
  type DayChange,
  type DayChangeInput,
  type MarketCalendar,
  type MarketDay,
  type MarketOverride,
  type MarketSegment,
  type SegmentDayChange,
  type SegmentNow,
  type TradingDay,
  type TradingDays,
} from "@/lib/api";
import { formatAgo, formatDate, formatIstMoment } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { FormAlert } from "./form-alert";
import { ChevronIcon } from "./icons";
import { SortHeader } from "./sortable";
import { TextField } from "./text-field";
import { Button, Card, EmptyState, Notice, PageHeader, Skeleton, StatusPill } from "./ui";

const DAYS = 30;
const SEGMENTS: { key: MarketSegment; name: string }[] = [
  { key: "NSE_EQ", name: "NSE cash" },
  { key: "NSE_FO", name: "NSE F&O" },
  { key: "BSE_FO", name: "BSE F&O" },
  { key: "MCX_FO", name: "MCX" },
];
const SEGMENT_NAMES: Record<string, string> = {
  ...Object.fromEntries(SEGMENTS.map((s) => [s.key, s.name])),
  BSE_EQ: "BSE cash",
};
const SOURCE_LABEL = {
  default: "Default",
  volrix: "Volrix",
  override: "Your change",
} as const;
const TRADING_SOURCE: Record<CalendarSource, string> = {
  default: "Default",
  volrix: "Holiday, partial",
  override: "Your change",
};
const CHOICES = [
  { value: "calendar", label: "As calendar" },
  { value: "open", label: "Open" },
  { value: "close", label: "Closed" },
] as const;

type Choice = (typeof CHOICES)[number]["value"];
type Hours = { start: string; end: string }[];

const shortDay = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  timeZone: "UTC",
});
const longDay = new Intl.DateTimeFormat("en-GB", {
  weekday: "short",
  day: "numeric",
  month: "short",
  timeZone: "UTC",
});

function dayLabel(value: string): string {
  return shortDay.format(new Date(`${value}T00:00:00Z`));
}

function longLabel(value: string): string {
  return longDay.format(new Date(`${value}T00:00:00Z`));
}

function addDays(value: string, days: number): string {
  const date = new Date(`${value}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function describeAction(override: MarketOverride): string {
  if (override.action === "close") return "Closed";
  if (override.action === "open") return "Open, default hours";
  return override.sessions.map((s) => `${s.start}–${s.end}`).join(", ");
}

function timings(day: MarketDay): string {
  if (!day.open)
    return ["Closed", day.titles.join(", ") || (day.notes.includes("Weekend") ? "Weekend" : "")]
      .filter(Boolean)
      .join(" · ");
  return day.sessions.map((s) => `${s.start}–${s.end}`).join(", ");
}

function unnamed(specials: string[], shown: string): string {
  const left = specials.filter((name) => !shown.includes(name));
  return left.length > 0 ? `Volrix lists: ${left.join(", ")}` : "";
}

export function MarketCalendarPage() {
  const calendar = useApi<MarketCalendar>(`/calendar?days=${DAYS}`);
  const trading = useApi<TradingDays>("/calendar/trading-days");
  const [changing, setChanging] = useState<string | null>(null);
  const [message, setMessage] = useState<{
    tone: "success" | "danger";
    text: string;
  } | null>(null);
  const [resetting, setResetting] = useState<string | null>(null);
  const data = calendar.data;
  const error = calendar.error ?? trading.error;

  function reload() {
    calendar.reload();
    trading.reload();
  }

  function change(date: string) {
    setMessage(null);
    setChanging(date);
    requestAnimationFrame(() => document.getElementById("day-editor")?.scrollIntoView({ block: "nearest" }));
  }

  async function reset(date: string) {
    setMessage(null);
    setResetting(date);
    try {
      await api<DayChange>(`/calendar/days/${date}`, {
        method: "PUT",
        body: {
          segments: Object.fromEntries(SEGMENTS.map((s) => [s.key, { change: "calendar", sessions: [] }])),
          reason: "",
        } satisfies DayChangeInput,
      });
      if (changing === date) setChanging(null);
      setMessage({
        tone: "success",
        text: `${longLabel(date)} follows the Volrix calendar again.`,
      });
      reload();
    } catch (error) {
      setMessage({
        tone: "danger",
        text: toApiError(error, "Couldn't reset the day. Try again.").message,
      });
    } finally {
      setResetting(null);
    }
  }

  return (
    <div className="general-page market-calendar">
      <PageHeader
        title="Market calendar"
        description="The days that trade, with their timings, IST. Weekdays trade on the default hours and Volrix holidays take days out. Change any day: your change wins over the Volrix calendar, also after it syncs again."
        actions={data && <SyncControl sync={data.sync} onSynced={reload} />}
      />
      {error && <Notice tone="danger">{error.message}</Notice>}
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
      {!data || !trading.data ? (
        !error && <Skeleton lines={8} />
      ) : (
        <div className="calendar-layout">
          <NowStrip now={data.now} mcxClose={data.mcx_close_today} />
          {changing && (
            <DayEditor
              key={changing}
              initial={changing}
              today={data.today}
              onCancel={() => setChanging(null)}
              onSaved={(text) => {
                setChanging(null);
                setMessage({ tone: "success", text });
                reload();
              }}
            />
          )}
          <details className="calendar-details">
            <summary>
              Every day, per segment <ChevronIcon size={15} />
            </summary>
            <CalendarTable calendar={data} onChange={change} />
          </details>
          <div className="calendar-agenda">
            <TradingDaysCard
              data={trading.data}
              today={data.today}
              logins={new Map(data.days.map((day) => [day.date, day.auto_login]))}
              onChange={change}
            />
            <ChangeList overrides={data.overrides} resetting={resetting} onEdit={change} onReset={reset} />
          </div>
        </div>
      )}
    </div>
  );
}

type Row = { kind: "trading"; date: string; day: TradingDay } | { kind: "closed"; date: string; days: ClosedDay[] };

function rows(data: TradingDays): Row[] {
  const items: Row[] = data.days.map((day) => ({
    kind: "trading",
    date: day.date,
    day,
  }));
  const closed = [...data.closed].sort((a, b) => a.date.localeCompare(b.date));
  for (const day of closed) {
    const last = items.find(
      (item): item is Extract<Row, { kind: "closed" }> =>
        item.kind === "closed" && addDays(item.days[item.days.length - 1].date, 1) === day.date,
    );
    const previous = last?.days[last.days.length - 1];
    if (
      last &&
      previous &&
      previous.reason === day.reason &&
      !previous.specials.length &&
      !day.specials.length &&
      !previous.changed &&
      !day.changed
    ) {
      last.days.push(day);
    } else {
      items.push({ kind: "closed", date: day.date, days: [day] });
    }
  }
  return items.sort((a, b) => a.date.localeCompare(b.date));
}

function TradingDaysCard({
  data,
  today,
  logins,
  onChange,
}: {
  data: TradingDays;
  today: string;
  logins: Map<string, { logins: number; skipped: number } | null>;
  onChange: (date: string) => void;
}) {
  return (
    <Card
      title="Trading days"
      description={`${data.days.length} trading days from ${formatDate(data.start)} to ${formatDate(data.end)}. Scheduled logins, streams and expiries follow this list.`}
      actions={
        <div className="calendar-agenda-actions">
          <Button size="sm" variant="primary" onClick={() => onChange(today)}>
            Change a day
          </Button>
          <a href="#calendar-changes" className="button button-ghost button-sm calendar-changes-link">
            Your changes <ChevronIcon size={14} />
          </a>
        </div>
      }
    >
      <ul className="trading-list">
        {rows(data).map((row) =>
          row.kind === "trading" ? (
            <TradingRow
              key={row.date}
              day={row.day}
              today={row.date === today}
              segments={data.segments}
              logins={logins.get(row.date)?.logins ?? 0}
              onChange={() => onChange(row.date)}
            />
          ) : (
            <ClosedRow
              key={row.date}
              days={row.days}
              today={row.days.some((day) => day.date === today)}
              onChange={onChange}
            />
          ),
        )}
      </ul>
    </Card>
  );
}

function TradingRow({
  day,
  today,
  segments,
  logins,
  onChange,
}: {
  day: TradingDay;
  today: boolean;
  segments: MarketSegment[];
  logins: number;
  onChange: () => void;
}) {
  const closed = segments.filter((segment) => !day.segments[segment]);
  const titles = [...new Set(Object.values(day.segments).flatMap((d) => d?.titles ?? []))];
  const specials = [...new Set(Object.values(day.segments).flatMap((d) => d?.specials ?? []))];
  const notes = [...new Set(Object.values(day.segments).flatMap((d) => (d?.source === "override" ? d.notes : [])))];
  const changed = day.changed || day.source === "override";
  const note = day.reason ?? notes[0] ?? "";
  const listed = unnamed(specials, [closed.length > 0 ? titles.join(", ") : "", note].join(", "));
  return (
    <li className={`trading-row${changed ? " trading-entry" : ""}`} aria-current={today ? "date" : undefined}>
      <div className="trading-date">
        <span className="cell-title">{day.weekday}</span>
        <time className="cell-meta" dateTime={day.date}>
          {dayLabel(day.date)}
        </time>
        {today && <span className="trading-today">Today</span>}
      </div>
      <div className="trading-main">
        <div className="trading-segments">
          {segments.map((segment) => {
            const marketDay = day.segments[segment];
            if (!marketDay) return <span key={segment} className="trading-segment-gap" aria-hidden="true" />;
            return (
              <span key={segment} className="trading-segment">
                <span className="trading-segment-name">{SEGMENT_NAMES[segment]}</span>
                <span className="trading-times">
                  {marketDay.sessions.map((session) => (
                    <span key={`${session.start}-${session.end}`}>
                      {session.start}–{session.end}
                    </span>
                  ))}
                </span>
              </span>
            );
          })}
        </div>
        <div className="cal-tags">
          <span className={`source-tag source-${changed ? "override" : day.source}`}>
            {changed ? "Your change" : TRADING_SOURCE[day.source]}
          </span>
          {closed.length > 0 && (
            <span className="cal-pre">
              {closed.map((segment) => SEGMENT_NAMES[segment]).join(", ")} closed
              {titles.length > 0 && ` (${titles.join(", ")})`}
            </span>
          )}
          {logins > 0 && <span className="cal-pre">Auto-login {logins}</span>}
        </div>
        {note && <span className="cal-note">{note}</span>}
        {listed && <span className="cal-note">{listed}</span>}
      </div>
      <div className="trading-actions">
        <Button size="sm" variant="ghost" onClick={onChange}>
          Change
        </Button>
      </div>
    </li>
  );
}

function ClosedRow({ days, today, onChange }: { days: ClosedDay[]; today: boolean; onChange: (date: string) => void }) {
  const first = days[0];
  const last = days[days.length - 1];
  const range = days.length > 1;
  const listed = unnamed(first.specials, first.reason);
  return (
    <li
      className={`trading-row trading-closed${first.changed ? " trading-entry" : ""}`}
      aria-current={today ? "date" : undefined}
    >
      <div className="trading-date">
        <span className="cell-title">{range ? `${first.weekday}–${last.weekday}` : first.weekday}</span>
        <span className="cell-meta">
          {range ? `${dayLabel(first.date)}–${dayLabel(last.date)}` : dayLabel(first.date)}
        </span>
        {today && <span className="trading-today">Today</span>}
      </div>
      <div className="trading-main">
        <span className="cell-meta">
          Closed · {first.reason}
          {first.changed && <span className="source-tag source-override">Your change</span>}
        </span>
        {first.specials.length > 0 && (
          <span className="cal-note cal-special">
            {listed && `${listed}. `}It trades only if you open it.
          </span>
        )}
      </div>
      <div className="trading-actions">
        {range ? (
          days.map((day) => (
            <Button key={day.date} size="sm" variant="ghost" onClick={() => onChange(day.date)}>
              Change {day.weekday}
            </Button>
          ))
        ) : (
          <Button size="sm" variant="ghost" onClick={() => onChange(first.date)}>
            Change
          </Button>
        )}
      </div>
    </li>
  );
}

function SyncControl({ sync, onSynced }: { sync: CalendarSync; onSynced: () => void }) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const failing = !!sync.last_error;

  async function refresh() {
    setBusy(true);
    setFailure(null);
    try {
      const result = await api<CalendarSync>("/calendar/sync", {
        method: "POST",
      });
      if (result.last_error) setFailure(result.last_error);
      onSynced();
    } catch (error) {
      setFailure(toApiError(error, "Couldn't sync the calendar. Try again.").message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="sync-control">
      <span className="sync-meta">
        {sync.last_success_at ? (
          <>
            Synced from Volrix {formatAgo(sync.last_success_at).toLowerCase()}
            {sync.mapped !== null && ` · ${sync.mapped} events`}
          </>
        ) : (
          "Not synced yet"
        )}
        {(failure ?? (failing ? sync.last_error : null)) && (
          <span className="sync-error">Last sync failed: {failure ?? sync.last_error}</span>
        )}
      </span>
      <Button onClick={refresh} busy={busy || sync.running} busyLabel="Syncing…">
        Refresh calendar
      </Button>
    </div>
  );
}

function NowStrip({ now, mcxClose }: { now: SegmentNow[]; mcxClose: string }) {
  return (
    <section className="now-strip" aria-label="Right now">
      {now.map((item) => (
        <div key={item.segment} className="now-item">
          <span className="now-name">{SEGMENT_NAMES[item.segment]}</span>
          {item.open ? (
            <StatusPill tone="success">Open until {item.session?.end}</StatusPill>
          ) : (
            <StatusPill tone="neutral">Closed</StatusPill>
          )}
          <span className="cell-meta">
            {item.open
              ? item.segment === "MCX_FO" && item.session?.name === "evening"
                ? `Evening session · today's close ${mcxClose}`
                : `${item.session?.name === "session" ? "Regular" : (item.session?.name ?? "")} session`
              : item.next_open
                ? `Opens ${formatIstMoment(item.next_open)}`
                : "No upcoming session"}
          </span>
        </div>
      ))}
    </section>
  );
}

function DayCell({ day }: { day: MarketDay }) {
  const title = day.titles.join(", ");
  const listed = unnamed(day.specials, [title, ...day.notes].join(", "));
  return (
    <td className={`cal-cell ${day.open ? "cal-open" : "cal-closed"}`}>
      {day.open ? (
        day.sessions.map((session) => (
          <span key={`${session.start}-${session.end}`} className="cal-status">
            {session.start}–{session.end}
          </span>
        ))
      ) : (
        <span className="cal-status">Closed</span>
      )}
      <span className="cal-tags">
        <span className={`source-tag source-${day.source}`}>{SOURCE_LABEL[day.source]}</span>
        {day.pre_open && <span className="cal-pre">Pre-open {day.pre_open.start}</span>}
      </span>
      {title && <span className="cal-title">{title}</span>}
      {listed && <span className="cal-note cal-special">{listed}</span>}
      {day.notes
        .filter((note) => note !== "Weekend" && note !== title && note !== day.titles[0])
        .map((note) => (
          <span key={note} className="cal-note">
            {note}
          </span>
        ))}
    </td>
  );
}

type CalendarDay = MarketCalendar["days"][number];

function CalendarTable({ calendar, onChange }: { calendar: MarketCalendar; onChange: (date: string) => void }) {
  const showLogins = calendar.days.some((day) => day.auto_login !== null);
  const segmentKey = calendar.segments.map((segment) => segment.key).join(",");
  const columns = useMemo<SortColumns<CalendarDay>>(
    () => ({
      day: (day) => Date.parse(`${day.date}T00:00:00Z`),
      ...Object.fromEntries(
        segmentKey
          .split(",")
          .filter(Boolean)
          .map((key) => [
            `segment:${key}`,
            (day: CalendarDay) => {
              const value = day.segments[key as MarketSegment];
              return value?.open ? (value.sessions[0]?.start ?? null) : null;
            },
          ]),
      ),
      logins: (day) => (day.auto_login && day.auto_login.logins + day.auto_login.skipped > 0 ? day.auto_login.logins : null),
    }),
    [segmentKey],
  );
  const table = useSort("market-calendar", columns);
  return (
    <div className="table-surface">
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Daily hours by market segment">
        <table className="data-table calendar-table">
          <thead>
            <tr>
              <SortHeader table={table} column="day">Day</SortHeader>
              {calendar.segments.map((segment) => (
                <SortHeader
                  key={segment.key}
                  table={table}
                  column={`segment:${segment.key}`}
                  title={`Sort by ${segment.name} opening time; closed days last`}
                >
                  {segment.name}
                </SortHeader>
              ))}
              {showLogins && <SortHeader table={table} column="logins">Auto-login</SortHeader>}
              <th scope="col">
                <span className="visually-hidden">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {table.apply(calendar.days).map((day) => {
              const values = calendar.segments.map((segment) => day.segments[segment.key]);
              const closed = values.every((v) => !v.open);
              const weekend = closed && values.every((v) => v.source === "default");
              return (
                <tr
                  key={day.date}
                  className={[day.today ? "cal-today" : "", weekend ? "cal-weekend" : ""].join(" ")}
                  aria-current={day.today ? "date" : undefined}
                >
                  <th scope="row" className="cal-day">
                    <span className="cell-title">{day.weekday}</span>
                    <span className="cell-meta">
                      {dayLabel(day.date)}
                      {day.today && <span className="chip">Today</span>}
                    </span>
                  </th>
                  {values.map((value) => (
                    <DayCell key={value.segment} day={value} />
                  ))}
                  {showLogins && (
                    <td className="cal-logins">
                      {day.auto_login && day.auto_login.logins + day.auto_login.skipped > 0 ? (
                        <>
                          {day.auto_login.logins > 0 && <span>Logs in {day.auto_login.logins}</span>}
                          {day.auto_login.skipped > 0 && (
                            <span className="cal-skip">No login {day.auto_login.skipped}</span>
                          )}
                        </>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                  )}
                  <td className="cal-actions">
                    <Button size="sm" variant="ghost" onClick={() => onChange(day.date)}>
                      Change
                    </Button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="table-footnote">
        Default: the editable hours in Settings → Market hours, Monday to Friday. Volrix: holidays from the Volrix
        calendar; its special sessions are listed but trade only once you open the day. Your change: wins over both,
        also after the next sync.
      </p>
    </div>
  );
}

function ChangeList({
  overrides,
  resetting,
  onEdit,
  onReset,
}: {
  overrides: MarketOverride[];
  resetting: string | null;
  onEdit: (date: string) => void;
  onReset: (date: string) => void;
}) {
  const byDate = new Map<string, MarketOverride[]>();
  for (const override of overrides) byDate.set(override.date, [...(byDate.get(override.date) ?? []), override]);
  return (
    <div id="calendar-changes" className="calendar-changes" tabIndex={-1}>
      <Card
        title="Your changes"
        description="Days you opened, closed or retimed, from today on. They win over the Volrix calendar, also after it syncs again."
      >
        {byDate.size === 0 ? (
          <EmptyState title="No changes">
            Use Change on any day to open a weekend or holiday, close a day or set an exchange&apos;s new timings.
          </EmptyState>
        ) : (
          <ul className="override-list">
            {[...byDate].map(([date, items]) => (
              <li key={date} className="override-row">
                <div className="override-main">
                  <span className="cell-title">{formatDate(date)}</span>
                  {items.map((override) => (
                    <span key={override.id} className="override-what">
                      {override.segments.map((s) => SEGMENT_NAMES[s]).join(", ")} · {describeAction(override)}
                    </span>
                  ))}
                  <span className="override-reason">{[...new Set(items.map((o) => o.reason))].join("; ")}</span>
                  <span className="cell-meta">
                    {items[0].created_by} · {formatIstMoment(items[0].updated_at ?? items[0].created_at)}
                  </span>
                </div>
                <div className="row-actions">
                  <Button size="sm" variant="ghost" onClick={() => onEdit(date)}>
                    Edit
                  </Button>
                  <Button
                    size="sm"
                    variant="danger"
                    onClick={() => onReset(date)}
                    busy={resetting === date}
                    busyLabel="Resetting…"
                  >
                    Reset
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}

function DayEditor({
  initial,
  today,
  onCancel,
  onSaved,
}: {
  initial: string;
  today: string;
  onCancel: () => void;
  onSaved: (message: string) => void;
}) {
  const [date, setDate] = useState(initial);
  const valid = /^\d{4}-\d{2}-\d{2}$/.test(date);
  const day = useApi<DayChange>(valid ? `/calendar/days/${date}` : null);
  const loaded = day.data?.date === date ? day.data : null;

  return (
    <section id="day-editor" className="card override-editor day-editor" aria-labelledby="day-editor-title">
      <header className="card-header">
        <div>
          <h2 id="day-editor-title">Change {valid ? longLabel(date) : "a day"}</h2>
          <p className="card-description">
            Pick what each segment does. Your change wins over the Volrix calendar, also when the scheduler syncs it
            again; As calendar goes back to what Volrix says.
          </p>
        </div>
        <TextField
          id="day-editor-date"
          label="Date"
          type="date"
          min={today}
          value={date}
          onChange={(event) => setDate(event.target.value)}
        />
      </header>
      {day.error && <Notice tone="danger">{day.error.message}</Notice>}
      {!loaded ? (
        !day.error && <Skeleton lines={4} />
      ) : (
        <DayForm key={date} day={loaded} onCancel={onCancel} onSaved={onSaved} />
      )}
    </section>
  );
}

function startChoice(item: SegmentDayChange): Choice {
  if (item.change === "calendar") return "calendar";
  return item.change === "close" ? "close" : "open";
}

function startHours(item: SegmentDayChange): Hours {
  const source = item.change !== "calendar" && item.now.open ? item.now : item.calendar.open ? item.calendar : null;
  return (source?.sessions ?? item.defaults).map((s) => ({
    start: s.start,
    end: s.end,
  }));
}

function DayForm({
  day,
  onCancel,
  onSaved,
}: {
  day: DayChange;
  onCancel: () => void;
  onSaved: (message: string) => void;
}) {
  const [choices, setChoices] = useState<Record<string, Choice>>(() =>
    Object.fromEntries(day.segments.map((item) => [item.segment, startChoice(item)])),
  );
  const [hours, setHours] = useState<Record<string, Hours>>(() =>
    Object.fromEntries(day.segments.map((item) => [item.segment, startHours(item)])),
  );
  const specials = [...new Set(day.segments.flatMap((item) => item.calendar.specials))];
  const [reason, setReason] = useState(day.reason ?? specials.join(", "));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const changing = Object.values(choices).some((choice) => choice !== "calendar");
  const hadChange = day.segments.some((item) => item.change !== "calendar");

  function choose(segment: string, choice: Choice) {
    setChoices((current) => ({ ...current, [segment]: choice }));
  }

  function setAll(choice: Choice) {
    setChoices(Object.fromEntries(day.segments.map((item) => [item.segment, choice])));
  }

  function setSessions(segment: string, sessions: Hours) {
    setHours((current) => ({ ...current, [segment]: sessions }));
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrors({});
    setFailure(null);
    if (changing && !reason.trim()) {
      setErrors({
        reason: "Enter a reason, for example the exchange circular.",
      });
      return;
    }
    setSaving(true);
    const body: DayChangeInput = {
      segments: Object.fromEntries(
        day.segments.map((item) => {
          const choice = choices[item.segment];
          return [
            item.segment,
            choice === "open" ? { change: "hours", sessions: hours[item.segment] } : { change: choice, sessions: [] },
          ];
        }),
      ),
      reason,
    };
    try {
      await api<DayChange>(`/calendar/days/${day.date}`, {
        method: "PUT",
        body,
      });
      onSaved(
        changing
          ? `${longLabel(day.date)} saved. Every service picks it up now.`
          : `${longLabel(day.date)} follows the Volrix calendar again.`,
      );
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      if (apiError && Object.keys(apiError.fields).length > 0) setErrors(apiError.fields);
      else setFailure(toApiError(error, "Couldn't save the day. Try again.").message);
    } finally {
      setSaving(false);
    }
  }

  if (!day.editable) {
    return (
      <div className="card-body">
        <p className="muted">This day has passed, so it can&apos;t be changed.</p>
        <Button variant="ghost" onClick={onCancel}>
          Close
        </Button>
      </div>
    );
  }

  return (
    <form className="card-body form" onSubmit={submit} noValidate>
      {failure && <FormAlert>{failure}</FormAlert>}
      {errors.date && <FormAlert>{errors.date}</FormAlert>}
      {specials.length > 0 && (
        <p className="cal-note cal-special">Volrix lists: {specials.join(", ")}. It trades only if you open it.</p>
      )}
      <div className="day-all">
        <span className="muted">All segments</span>
        {CHOICES.map((choice) => (
          <button key={choice.value} type="button" className="link-button" onClick={() => setAll(choice.value)}>
            {choice.label}
          </button>
        ))}
      </div>
      <ul className="day-segments">
        {day.segments.map((item) => {
          const choice = choices[item.segment];
          const sessions = hours[item.segment];
          const error = errors[`segments.${item.segment}`];
          return (
            <li key={item.segment} className="day-segment" data-choice={choice}>
              <div className="day-segment-head">
                <span className="day-segment-name">{item.name}</span>
                <span className="day-segment-calendar">Calendar: {timings(item.calendar)}</span>
                <div className="toggle-row" role="radiogroup" aria-label={`${item.name} on ${longLabel(day.date)}`}>
                  {CHOICES.map((option) => (
                    <button
                      key={option.value}
                      type="button"
                      role="radio"
                      className="toggle-chip"
                      aria-checked={choice === option.value}
                      onClick={() => choose(item.segment, option.value)}
                    >
                      {option.label}
                    </button>
                  ))}
                </div>
              </div>
              {choice === "open" && (
                <div className="session-list">
                  {sessions.map((session, index) => (
                    <div key={index} className="session-row">
                      <input
                        aria-label={`${item.name} session ${index + 1} start`}
                        className="time-input"
                        inputMode="numeric"
                        aria-invalid={error ? true : undefined}
                        value={session.start}
                        onChange={(event) =>
                          setSessions(
                            item.segment,
                            sessions.map((s, i) => (i === index ? { ...s, start: event.target.value } : s)),
                          )
                        }
                      />
                      <span aria-hidden="true">–</span>
                      <input
                        aria-label={`${item.name} session ${index + 1} end`}
                        className="time-input"
                        inputMode="numeric"
                        aria-invalid={error ? true : undefined}
                        value={session.end}
                        onChange={(event) =>
                          setSessions(
                            item.segment,
                            sessions.map((s, i) => (i === index ? { ...s, end: event.target.value } : s)),
                          )
                        }
                      />
                      {sessions.length > 1 && (
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() =>
                            setSessions(
                              item.segment,
                              sessions.filter((_, i) => i !== index),
                            )
                          }
                        >
                          Remove
                        </Button>
                      )}
                      {index === sessions.length - 1 && sessions.length < 4 && (
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() =>
                            setSessions(item.segment, [...sessions, { start: session.end, end: session.end }])
                          }
                        >
                          Add session
                        </Button>
                      )}
                    </div>
                  ))}
                  {item.defaults.length > 0 &&
                    item.defaults.map((x) => `${x.start}-${x.end}`).join() !==
                      sessions.map((x) => `${x.start}-${x.end}`).join() && (
                      <button
                        type="button"
                        className="link-button day-defaults"
                        onClick={() =>
                          setSessions(
                            item.segment,
                            item.defaults.map((s) => ({
                              start: s.start,
                              end: s.end,
                            })),
                          )
                        }
                      >
                        Use the default hours ({item.defaults.map((s) => `${s.start}–${s.end}`).join(", ")})
                      </button>
                    )}
                </div>
              )}
              {error && <p className="field-error">{error}</p>}
            </li>
          );
        })}
      </ul>
      {changing && (
        <TextField
          id="day-editor-reason"
          label="Reason"
          required
          maxLength={300}
          placeholder="e.g. NSE circular: Muhurat trading 18:15–19:15"
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          error={errors.reason}
        />
      )}
      <div className="form-actions form-actions-start">
        <Button variant="primary" type="submit" busy={saving} busyLabel="Saving…" disabled={!changing && !hadChange}>
          {changing || !hadChange ? "Save" : "Go back to the calendar"}
        </Button>
        <Button variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
