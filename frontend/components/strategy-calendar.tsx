"use client";

import Link from "next/link";
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
  type MouseEvent,
  type PointerEvent,
  type ReactNode,
} from "react";

import { ApiError, type StrategyKind } from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { CalendarIcon, ChevronIcon, SearchIcon } from "./icons";
import { SettingsLink } from "./settings";
import { CalendarStrategyPopup } from "./strategy-calendar-popup";
import { isLiveKind, KIND_LABEL, KIND_TITLE, kindOf } from "./strategy-badges";
import { ScheduleDialog, sendChanges, type CalendarChange, type DayState } from "./strategy-schedule-dialog";
import { Button, Notice, PageHeader, Skeleton } from "./ui";

type Entry = { strategy_id: number; state: DayState; reason: string; override: "run" | "skip" | null; note: string };
type MarketDay = {
  segment: string;
  name: string;
  open: boolean;
  hours: string | null;
  titles: string[];
  source: string;
};
type CalendarEventOut = { kind: string; family: string; label: string; title: string; detail: string; minor: boolean };
type Job = { at: string; until: string | null; kind: "job" | "login" | "stream"; label: string; detail: string };
type Day = {
  date: string;
  weekday: string;
  today: boolean;
  markets: MarketDay[];
  events: CalendarEventOut[];
  jobs: Job[];
  entries: Entry[];
};
type Market = "indices" | "stocks" | "mcx" | "delta";
type Rule = {
  id: number;
  name: string;
  symbol: string;
  segment: string;
  market: Market;
  mode: string;
  kind?: StrategyKind;
  autorun: boolean;
  runs_once?: boolean;
  autorun_setting?: boolean;
  desired_state?: string;
  state: string;
  rule: string;
  trading_days_by: "all" | "days" | "dte";
  trading_days: number[];
  editable: boolean;
};
type Schedule = { today: string; start: string; strategies: Rule[]; days: Day[] };
type Action = "skip" | "run" | "clear";
type Cell = { id: number; date: string };
type Selection = { anchor: Cell; focus: Cell };
type Undo = { label: string; changes: CalendarChange[] };
type Plan = { date: string; ids: number[] }[];

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const SPANS = [7, 14, 21, 42];
const MARKETS: { key: Market; label: string }[] = [
  { key: "indices", label: "Indices" },
  { key: "stocks", label: "Stocks F&O" },
  { key: "mcx", label: "MCX" },
  { key: "delta", label: "Delta" },
];
const ACTIONS: { action: Action; label: string; hint: string }[] = [
  { action: "skip", label: "Don't run", hint: "skips the day even if it is one of their run days." },
  {
    action: "run",
    label: "Run",
    hint: "adds the day even if it isn't one of their run days (its market must be open).",
  },
  {
    action: "clear",
    label: "Undo changes",
    hint: "removes these day changes, so each follows its own run days again.",
  },
];
const DONE_LABEL: Record<Action, string> = {
  skip: "Skipped",
  run: "Added",
  clear: "Back to the run days:",
};
const KEY_ACTION: Record<string, Action> = { r: "run", s: "skip", u: "clear" };
const UNDO_MS = 20_000;
const RESULT_LABEL: Record<Action, string> = {
  skip: "Skipped",
  run: "Added",
  clear: "Follows its run days",
};
const STATE_LABEL: Record<DayState, string> = {
  runs: "Runs",
  added: "Added for this date",
  skipped: "Skipped for this date",
  off: "Not one of its days",
  closed: "Market closed",
  unknown: "Days to expiry not known",
};
const dayNumber = new Intl.DateTimeFormat("en-IN", { day: "numeric", timeZone: "UTC" });
const monthDay = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", timeZone: "UTC" });
const fullDay = new Intl.DateTimeFormat("en-IN", { weekday: "long", day: "numeric", month: "long", timeZone: "UTC" });

function asDate(iso: string): Date {
  return new Date(`${iso}T00:00:00Z`);
}

function addDays(iso: string, count: number): string {
  const day = asDate(iso);
  day.setUTCDate(day.getUTCDate() + count);
  return day.toISOString().slice(0, 10);
}

function message(reason: unknown, fallback: string): string {
  return reason instanceof ApiError ? reason.message : fallback;
}

function nextAction(entry: Entry): "run" | "skip" | null | undefined {
  if (entry.override) return null;
  if (entry.state === "runs" || entry.state === "unknown") return "skip";
  if (entry.state === "off") return "run";
  return undefined;
}

function changes(action: Action, entry: Entry | undefined): string | null {
  if (!entry) return "not in this range";
  if (action === "skip") {
    if (entry.state === "runs" || entry.state === "added" || entry.state === "unknown") return null;
    return entry.state === "skipped" ? "already skipped" : STATE_LABEL[entry.state].toLowerCase();
  }
  if (action === "run") {
    if (entry.state === "off" || entry.state === "skipped") return null;
    return entry.state === "closed" ? "market closed" : "already runs";
  }
  return entry.override ? null : "nothing to undo";
}

function shortDay(iso: string): string {
  return `${WEEKDAYS[(asDate(iso).getUTCDay() + 6) % 7]} ${monthDay.format(asDate(iso))}`;
}

function ModeMark({ mode, kind }: { mode: string; kind?: StrategyKind }) {
  const shown = kindOf(kind ?? mode);
  const live = isLiveKind(shown);
  return (
    <span className="sc-mode" data-mode={live ? "live" : "paper"} title={KIND_TITLE[shown]}>
      {KIND_LABEL[shown]}
    </span>
  );
}

type Bulk = { action: Action; dates: string[]; ids: number[] };

function BulkPreview({
  bulk,
  rules,
  entries,
  today,
  busy,
  onConfirm,
  onCancel,
}: {
  bulk: Bulk;
  rules: Map<number, Rule>;
  entries: Map<string, Entry>;
  today: string;
  busy: boolean;
  onConfirm: (plan: { date: string; ids: number[] }[]) => void;
  onCancel: () => void;
}) {
  const { action, dates, ids } = bulk;
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    end.current?.scrollIntoView({ block: "nearest" });
  }, [action]);
  const rows = ids
    .map((id) => rules.get(id))
    .filter((rule): rule is Rule => Boolean(rule))
    .map((rule) => {
      const outcomes = dates.map((date) => {
        const entry = entries.get(`${rule.id}:${date}`);
        return { date, entry, reason: changes(action, entry) };
      });
      return { rule, outcomes, changed: outcomes.filter((item) => item.reason === null) };
    });
  const plan = dates
    .map((date) => ({
      date,
      ids: rows.filter((row) => row.changed.some((item) => item.date === date)).map((row) => row.rule.id),
    }))
    .filter((item) => item.ids.length > 0);
  const total = plan.reduce((sum, item) => sum + item.ids.length, 0);
  const touched = rows.filter((row) => row.changed.length > 0);
  const live = touched.filter((row) => row.rule.mode === "live").length;
  const span =
    dates.length === 1
      ? fullDay.format(asDate(dates[0]))
      : `${dates.length} days, ${shortDay(dates[0])} to ${shortDay(dates[dates.length - 1])}`;
  const title = ACTIONS.find((item) => item.action === action)?.label ?? action;
  const single = dates.length === 1;
  return (
    <div className="sc-preview" role="group" aria-label="Check before applying">
      <p className="sc-preview-title">
        {title}: {span}
      </p>
      <p className="sc-muted">
        {total === 0
          ? "Nothing would change."
          : action === "skip" && single
            ? `Skips ${plural(touched.length)} scheduled for ${monthDay.format(asDate(dates[0]))}${live > 0 ? `, ${live} of them live` : ""}.`
            : `${total} change${total === 1 ? "" : "s"} for ${touched.length} of ${plural(ids.length)}${live > 0 ? `, ${live} of them live` : ""}.`}
      </p>
      {action === "skip" && plan.some((item) => item.date === today) && (
        <p className="sc-preview-note">
          Today: a strategy that has already started today keeps trading today; the skip applies from its next start of
          a day. Open legs are not touched.
        </p>
      )}
      <ul className="sc-preview-list">
        {rows.map(({ rule, outcomes, changed }) => (
          <li key={rule.id} data-unchanged={changed.length === 0 || undefined}>
            <ModeMark mode={rule.mode} kind={rule.kind} />
            <span className="sc-preview-name">
              <span className="sc-preview-label" title={rule.name}>
                {rule.name}
              </span>
              {!rule.autorun && <span className="sc-muted">Autorun is off, so the calendar doesn&apos;t start it</span>}
              <span className="sc-muted">
                {single
                  ? outcomes[0].reason === null
                    ? `${outcomes[0].entry ? STATE_LABEL[outcomes[0].entry.state] : ""} → ${RESULT_LABEL[action]}`
                    : `No change: ${outcomes[0].reason}`
                  : changed.length === 0
                    ? `No change: ${[...new Set(outcomes.map((item) => item.reason))].join(", ")}`
                    : `${RESULT_LABEL[action]} on ${changed.map((item) => shortDay(item.date)).join(", ")}`}
              </span>
            </span>
          </li>
        ))}
      </ul>
      <div className="sc-bulk-actions" ref={end}>
        <Button size="sm" variant="ghost" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
        <Button
          size="sm"
          variant="primary"
          disabled={total === 0}
          busy={busy}
          busyLabel="Applying…"
          onClick={() => onConfirm(plan)}
        >
          {title}: apply {total} change{total === 1 ? "" : "s"}
        </Button>
      </div>
    </div>
  );
}

function plural(count: number): string {
  return `${count} strateg${count === 1 ? "y" : "ies"}`;
}

function runsOn(state: DayState | undefined): boolean {
  return state === "runs" || state === "added";
}

function cellOf(target: EventTarget | null): Cell | null {
  const node = target instanceof Element ? target.closest<HTMLElement>("[data-cell]") : null;
  if (!node || !node.dataset.date) return null;
  return { id: Number(node.dataset.id), date: node.dataset.date };
}

function sameCell(a: Cell | null | undefined, b: Cell | null | undefined): boolean {
  return Boolean(a && b && a.id === b.id && a.date === b.date);
}

function Section({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="sc-section">
      <header>
        <h3>{title}</h3>
        {aside}
      </header>
      {children}
    </section>
  );
}

function UndoButton({ onUndo }: { onUndo: () => void }) {
  return (
    <button type="button" className="sc-link" onClick={onUndo}>
      Undo
    </button>
  );
}

function DayPanel({
  day,
  rules,
  entries,
  today,
  editable,
  onMove,
  onApply,
  onUndoOne,
  onOpen,
}: {
  day: Day;
  rules: Map<number, Rule>;
  entries: Map<string, Entry>;
  today: string;
  editable: boolean;
  onMove: (by: number) => void;
  onApply: (action: Action, plan: Plan) => Promise<boolean>;
  onUndoOne: (id: number) => void;
  onOpen: (id: number) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<Bulk | null>(null);
  const autorun = day.entries.filter((entry) => rules.get(entry.strategy_id)?.autorun);
  const running = autorun.filter((entry) => entry.state === "runs" || entry.state === "added");
  const changed = day.entries.filter((entry) => entry.override);
  const conflicts = changed.filter((entry) => entry.state === "closed");
  const shownPreview = preview && preview.dates[0] === day.date ? preview : null;

  async function confirm(plan: Plan) {
    if (!shownPreview) return;
    setBusy(true);
    if (await onApply(shownPreview.action, plan)) setPreview(null);
    setBusy(false);
  }

  return (
    <div className="sc-panel-body">
      <div className="sc-panel-title">
        <button type="button" className="sc-icon" onClick={() => onMove(-1)} aria-label="Previous day">
          ‹
        </button>
        <div>
          <h2>{fullDay.format(asDate(day.date))}</h2>
          {day.today && <span className="sc-pill">Today</span>}
        </div>
        <button type="button" className="sc-icon" onClick={() => onMove(1)} aria-label="Next day">
          ›
        </button>
      </div>

      <Section title="Markets" aside={<Link href="/calendar">Edit</Link>}>
        <ul className="sc-rows">
          {day.markets.map((market) => (
            <li key={market.segment}>
              <span>{market.name}</span>
              <span className={market.open ? "sc-num" : "sc-muted"}>
                {market.open ? market.hours : (market.titles[0] ?? "Closed")}
                {market.source === "override" && <i className="sc-changed" title="Your change" />}
              </span>
            </li>
          ))}
        </ul>
      </Section>

      {day.events.length > 0 && (
        <Section title="Events">
          <ul className="sc-events">
            {day.events.map((event, index) => (
              <li key={index} data-kind={event.kind} title={event.detail}>
                {event.title}
              </li>
            ))}
          </ul>
        </Section>
      )}

      <Section title="Strategies" aside={<span className="sc-muted">{running.length} scheduled</span>}>
        {conflicts.length > 0 && editable && (
          <p className="scr-conflict">
            {conflicts.length === 1 ? "1 change is" : `${conflicts.length} changes are`} on a closed market and have no
            effect.
          </p>
        )}
        {running.length > 0 && (
          <ul className="scr-day-list">
            {running.map((entry) => {
              const rule = rules.get(entry.strategy_id);
              if (!rule) return null;
              return (
                <li key={entry.strategy_id}>
                  <button type="button" className="scr-open" onClick={() => onOpen(rule.id)} title={`Open ${rule.name}`}>
                    <ModeMark mode={rule.mode} kind={rule.kind} />
                    <span>{rule.name}</span>
                    {entry.state === "added" && <span className="sc-muted">added</span>}
                  </button>
                </li>
              );
            })}
          </ul>
        )}
        {changed.length > 0 && (
          <ul className="sc-rows">
            {changed.map((entry) => (
              <li key={entry.strategy_id}>
                <span className="sc-wrap">
                  {rules.get(entry.strategy_id) && <ModeMark mode={rules.get(entry.strategy_id)?.mode ?? ""} kind={rules.get(entry.strategy_id)?.kind} />}{" "}
                  {rules.get(entry.strategy_id)?.name}
                  <span className="sc-muted"> · {entry.override === "skip" ? "skipped" : "added"}</span>
                  {entry.state === "closed" && <span className="scr-warn"> · market closed</span>}
                </span>
                {editable && <UndoButton onUndo={() => onUndoOne(entry.strategy_id)} />}
              </li>
            ))}
          </ul>
        )}
        {editable && shownPreview ? (
          <BulkPreview
            bulk={shownPreview}
            rules={rules}
            entries={entries}
            today={today}
            busy={busy}
            onConfirm={(plan) => void confirm(plan)}
            onCancel={() => setPreview(null)}
          />
        ) : editable ? (
          <div className="sc-bulk-actions">
            {running.length > 0 && (
              <Button
                size="sm"
                onClick={() =>
                  setPreview({ action: "skip", dates: [day.date], ids: running.map((entry) => entry.strategy_id) })
                }
                title="Shows the strategies first; nothing changes until you confirm"
              >
                Skip the {running.length} scheduled for {monthDay.format(asDate(day.date))}…
              </Button>
            )}
            {changed.length > 0 && (
              <Button
                size="sm"
                variant="ghost"
                onClick={() =>
                  setPreview({ action: "clear", dates: [day.date], ids: changed.map((entry) => entry.strategy_id) })
                }
              >
                Undo {changed.length} change{changed.length === 1 ? "" : "s"}…
              </Button>
            )}
          </div>
        ) : (
          <p className="sc-muted">Past day.</p>
        )}
      </Section>

      <details className="sc-jobs">
        <summary>
          Scheduled jobs <span className="sc-muted">{day.jobs.length}</span>
          <ChevronIcon size={14} />
        </summary>
        <ol className="sc-timeline">
          {day.jobs.map((job, index) => (
            <li key={index} data-kind={job.kind} title={job.detail}>
              <span className="sc-time">
                {job.at}
                {job.until && `–${job.until}`}
              </span>
              <span className="sc-job">{job.label}</span>
            </li>
          ))}
        </ol>
        <SettingsLink tab="schedules" className="sc-link">
          Change times
        </SettingsLink>
      </details>
    </div>
  );
}

function PickBar({
  ids,
  days,
  rules,
  entries,
  today,
  busy,
  onApply,
  onClear,
}: {
  ids: number[];
  days: Day[];
  rules: Map<number, Rule>;
  entries: Map<string, Entry>;
  today: string;
  busy: boolean;
  onApply: (action: Action, plan: Plan) => Promise<boolean>;
  onClear: () => void;
}) {
  const [date, setDate] = useState<string>("all");
  const [preview, setPreview] = useState<Action | null>(null);
  const dates = date === "all" ? days.map((day) => day.date) : days.some((day) => day.date === date) ? [date] : [];
  return (
    <>
      <div className="sc-pickbar" role="region" aria-label="Change selected strategies">
        <strong>{ids.length} selected</strong>
        <select aria-label="Day" value={date} onChange={(event) => setDate(event.target.value)}>
          <option value="all">All days shown</option>
          {days.map((day) => (
            <option key={day.date} value={day.date}>
              {day.weekday} {monthDay.format(asDate(day.date))}
            </option>
          ))}
        </select>
        <div className="sc-pick-actions">
          {ACTIONS.map((item) => (
            <button
              key={item.action}
              type="button"
              title={`${item.label}: ${item.hint} Shows what changes before applying.`}
              aria-pressed={preview === item.action}
              disabled={busy || dates.length === 0}
              onClick={() => setPreview(preview === item.action ? null : item.action)}
            >
              {item.label}…
            </button>
          ))}
        </div>
        <button
          type="button"
          className="sc-icon sc-clear"
          onClick={onClear}
          aria-label="Clear selection"
          title="Clear selection"
        >
          ×
        </button>
      </div>
      {preview && dates.length > 0 && (
        <div className="sc-pick-preview">
          <BulkPreview
            bulk={{ action: preview, dates, ids }}
            rules={rules}
            entries={entries}
            today={today}
            busy={busy}
            onConfirm={async (plan) => {
              if (await onApply(preview, plan)) setPreview(null);
            }}
            onCancel={() => setPreview(null)}
          />
        </div>
      )}
    </>
  );
}

function GroupRows({
  label,
  group,
  days,
  today,
  entries,
  pending,
  picked,
  collapsed,
  selectedDay,
  selectedRule,
  range,
  cursor,
  nextRun,
  onPick,
  onPickAll,
  onCollapse,
  onOpen,
  onEdit,
}: {
  label: string;
  group: Rule[];
  days: Day[];
  today: string;
  entries: Map<string, Entry>;
  pending: string | null;
  picked: Set<number>;
  collapsed: boolean;
  selectedDay: string | undefined;
  selectedRule: number | undefined;
  range: { ids: Set<number>; dates: Set<string> } | null;
  cursor: string | null;
  nextRun: Map<number, string>;
  onPick: (id: number) => void;
  onPickAll: (ids: number[], on: boolean) => void;
  onCollapse: () => void;
  onOpen: (rule: Rule) => void;
  onEdit: (rule: Rule) => void;
}) {
  const all = group.length > 0 && group.every((rule) => picked.has(rule.id));
  return (
    <>
      <tr className="sc-group">
        <th scope="rowgroup" className="sc-corner">
          <div className="sc-group-head">
            <input
              type="checkbox"
              checked={all}
              aria-label={`Select all ${label}`}
              onChange={() =>
                onPickAll(
                  group.map((rule) => rule.id),
                  !all,
                )
              }
            />
            <button type="button" className="sc-group-toggle" aria-expanded={!collapsed} onClick={onCollapse}>
              <ChevronIcon size={14} />
              {label} <span className="sc-muted">{group.length}</span>
            </button>
          </div>
        </th>
        <td colSpan={days.length} onClick={onCollapse} />
      </tr>
      {!collapsed &&
        group.map((rule) => {
          const next = nextRun.get(rule.id);
          const armed = rule.autorun || rule.runs_once;
          return (
            <tr
              key={rule.id}
              data-selected={selectedRule === rule.id || undefined}
              data-picked={picked.has(rule.id) || undefined}
            >
              <th scope="row" className="sc-name">
                <input
                  type="checkbox"
                  className="sc-row-pick"
                  checked={picked.has(rule.id)}
                  aria-label={`Select ${rule.name}`}
                  onChange={() => onPick(rule.id)}
                />
                <button
                  type="button"
                  className="scr-name-open"
                  onClick={() => onOpen(rule)}
                  title={`${rule.name} (${KIND_LABEL[kindOf(rule.kind ?? rule.mode)].toLowerCase()}, ${
                    rule.autorun ? "autorun on" : rule.runs_once ? "runs once" : "not running"
                  }) · ${rule.rule}${next ? ` · next run ${shortDay(next)}` : ""}: open it`}
                >
                  <i
                    className="sc-dot"
                    data-on={rule.autorun || undefined}
                    data-once={rule.runs_once || undefined}
                    aria-label={rule.autorun ? "Autorun on" : rule.runs_once ? "Runs once" : "Not running"}
                  />
                  <ModeMark mode={rule.mode} kind={rule.kind} />
                  <span className="sc-name-text">{rule.name}</span>
                </button>
                <button
                  type="button"
                  className="scr-name-edit"
                  onClick={() => onEdit(rule)}
                  aria-label={`Edit the run schedule of ${rule.name}`}
                  title={`Edit schedule… (${rule.rule})`}
                >
                  <CalendarIcon size={14} />
                </button>
              </th>
              {days.map((day) => {
                const entry = entries.get(`${rule.id}:${day.date}`);
                if (!entry) return <td key={day.date} />;
                const action = nextAction(entry);
                const past = day.date < today;
                const key = `${rule.id}:${day.date}`;
                const conflict = entry.state === "closed" && entry.override !== null;
                const verb =
                  action === "skip"
                    ? "click to skip this date"
                    : action === "run"
                      ? "click to run on this date"
                      : action === null
                        ? "click to undo"
                        : "";
                const hint = verb && !armed ? `${verb} (not running: it applies once the strategy is started)` : verb;
                const detail = entry.reason && entry.state !== "runs" ? ` (${entry.reason})` : "";
                return (
                  <td
                    key={day.date}
                    data-selected={selectedDay === day.date || undefined}
                    data-today={day.today || undefined}
                    data-range={(range?.ids.has(rule.id) && range.dates.has(day.date)) || undefined}
                  >
                    <button
                      type="button"
                      className="sc-cell"
                      data-cell={key}
                      data-id={rule.id}
                      data-date={day.date}
                      data-state={entry.state}
                      data-autorun={rule.autorun || undefined}
                      data-next={next === day.date || undefined}
                      data-conflict={conflict || undefined}
                      data-pending={pending === key || undefined}
                      aria-disabled={past || action === undefined || undefined}
                      tabIndex={cursor === key ? 0 : -1}
                      title={`${rule.name}, ${fullDay.format(asDate(day.date))}: ${STATE_LABEL[entry.state]}${detail}${
                        conflict ? ` · your "${entry.override}" change has no effect` : ""
                      }${entry.note ? ` · ${entry.note}` : ""}${next === day.date ? " · next run" : ""}${
                        !past && hint ? `. ${hint}` : ""
                      }`}
                      aria-label={`${rule.name}, ${fullDay.format(asDate(day.date))}: ${STATE_LABEL[entry.state]}${
                        next === day.date ? ", next run" : ""
                      }`}
                    />
                  </td>
                );
              })}
            </tr>
          );
        })}
    </>
  );
}

function Key() {
  return (
    <details className="sc-key">
      <summary>Key</summary>
      <div className="scr-key-body">
        <ul className="sc-legend">
          <li>
            <i className="sc-cell" data-state="runs" data-autorun="true" /> Runs
          </li>
          <li>
            <i className="sc-cell" data-state="runs" data-autorun="true" data-next="true" /> Next run
          </li>
          <li>
            <i className="sc-cell" data-state="runs" /> Would run, not running
          </li>
          <li>
            <i className="sc-cell" data-state="added" data-autorun="true" /> Added for that day
          </li>
          <li>
            <i className="sc-cell" data-state="skipped" /> Skipped for that day
          </li>
          <li>
            <i className="sc-cell" data-state="off" /> Not a run day
          </li>
          <li>
            <i className="sc-cell" data-state="closed" /> Market closed
          </li>
          <li>
            <i className="sc-cell" data-state="closed" data-conflict="true" /> Your change, market closed
          </li>
          <li>
            <i className="sc-mark-expiry" /> Expiry
          </li>
          <li>
            <i className="sc-mark-special" /> Event or your change
          </li>
        </ul>
        <p className="scr-keys">
          Click a cell to skip or add the day. Drag across cells, or Shift-click, to pick a range (on a phone, turn on
          Select range). Keys: arrows move, Shift+arrows extend, <kbd>S</kbd> skip, <kbd>R</kbd> run, <kbd>U</kbd> back
          to the run days, <kbd>Esc</kbd> clear, <kbd>Ctrl</kbd>+<kbd>Z</kbd> undo the last change.
        </p>
      </div>
    </details>
  );
}

function RangeBar({
  count,
  strategies,
  dates,
  plans,
  confirming,
  busy,
  onAction,
  onClear,
}: {
  count: number;
  strategies: number;
  dates: string[];
  plans: Record<Action, { changes: number; live: number; idle: number }>;
  confirming: Action | null;
  busy: boolean;
  onAction: (action: Action) => void;
  onClear: () => void;
}) {
  const span =
    dates.length === 0
      ? "no day from today on"
      : dates.length === 1
        ? shortDay(dates[0])
        : `${shortDay(dates[0])} – ${shortDay(dates[dates.length - 1])}`;
  const confirm = confirming ? plans[confirming] : null;
  return (
    <div className="sc-pickbar scr-rangebar" role="region" aria-label="Change the picked days">
      <strong>
        {count} cell{count === 1 ? "" : "s"}
      </strong>
      <span className="scr-range-span">
        {plural(strategies)} · {span}
      </span>
      <div className="sc-pick-actions">
        {ACTIONS.map((item) => {
          const plan = plans[item.action];
          const asking = confirming === item.action;
          return (
            <button
              key={item.action}
              type="button"
              data-confirm={asking || undefined}
              disabled={busy || plan.changes === 0}
              title={`${item.label}: ${item.hint}`}
              onClick={() => onAction(item.action)}
            >
              {asking
                ? `Confirm: ${item.label.toLowerCase()} ${plan.changes}`
                : `${item.action === "clear" ? "Follow run days" : item.label} ${plan.changes}`}
            </button>
          );
        })}
      </div>
      <button type="button" className="sc-icon sc-clear" onClick={onClear} aria-label="Clear the range" title="Clear (Esc)">
        ×
      </button>
      {confirm && (
        <p className="scr-range-note">
          {confirm.live} live strateg{confirm.live === 1 ? "y" : "ies"} change: real orders follow these days. Click again to
          confirm.
        </p>
      )}
      {!confirm && plans.run.idle + plans.skip.idle > 0 && (
        <p className="scr-range-note">Some aren&apos;t running: the change applies once they are started.</p>
      )}
    </div>
  );
}

export function StrategyCalendar() {
  const [start, setStart] = useState<string | null>(null);
  const [span, setSpan] = useState(7);
  const schedule = useApi<Schedule>(`/calendar/strategies?days=${span}${start ? `&start=${start}` : ""}`);
  const reload = schedule.reload;
  const [panelDate, setPanelDate] = useState<string | null>(null);
  const [popup, setPopup] = useState<number | null>(null);
  const [editing, setEditing] = useState<number | null>(null);
  const [version, setVersion] = useState(0);
  const [query, setQuery] = useState("");
  const [market, setMarket] = useState<Market | "all">("all");
  const [autorunOnly, setAutorunOnly] = useState(false);
  const [changedOnly, setChangedOnly] = useState(false);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [folded, setFolded] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [selection, setSelection] = useState<Selection | null>(null);
  const [cursor, setCursor] = useState<Cell | null>(null);
  const [selectMode, setSelectMode] = useState(false);
  const [confirming, setConfirming] = useState<Action | null>(null);
  const [undo, setUndo] = useState<Undo | null>(null);
  const [undoing, setUndoing] = useState(false);
  const drag = useRef<{ anchor: Cell; moved: boolean } | null>(null);
  const undoButton = useRef<HTMLButtonElement>(null);
  const dragged = useRef(false);
  const body = useRef<HTMLTableSectionElement>(null);
  const data = schedule.data;
  const rules = useMemo(() => new Map((data?.strategies ?? []).map((rule) => [rule.id, rule])), [data]);
  const entries = useMemo(() => {
    const out = new Map<string, Entry>();
    for (const day of data?.days ?? []) {
      for (const entry of day.entries) out.set(`${entry.strategy_id}:${day.date}`, entry);
    }
    return out;
  }, [data]);
  const counts = useMemo(() => {
    const out = new Map<Market, number>();
    for (const rule of data?.strategies ?? []) out.set(rule.market, (out.get(rule.market) ?? 0) + 1);
    return out;
  }, [data]);
  const nextRun = useMemo(() => {
    const out = new Map<number, string>();
    if (!data) return out;
    for (const rule of data.strategies) {
      if (!rule.autorun && !rule.runs_once) continue;
      const day = data.days.find(
        (item) => item.date >= data.today && runsOn(entries.get(`${rule.id}:${item.date}`)?.state),
      );
      if (day) out.set(rule.id, day.date);
    }
    return out;
  }, [data, entries]);

  const groups = useMemo(() => {
    if (!data) return [];
    const term = query.trim().toLowerCase();
    const shown = data.strategies.filter((rule) => {
      if (term && !`${rule.name} ${rule.symbol}`.toLowerCase().includes(term)) return false;
      if (market !== "all" && rule.market !== market) return false;
      if (autorunOnly && !rule.autorun) return false;
      if (changedOnly && !data.days.some((day) => entries.get(`${rule.id}:${day.date}`)?.override)) return false;
      return true;
    });
    return MARKETS.map((m) => [m.label, shown.filter((rule) => rule.market === m.key)] as const).filter(
      ([, group]) => group.length > 0,
    );
  }, [data, query, market, autorunOnly, changedOnly, entries]);

  const visible = groups.flatMap(([, group]) => group.map((rule) => rule.id));
  const rowIds = useMemo(
    () => groups.flatMap(([label, group]) => (folded.has(label) ? [] : group.map((rule) => rule.id))),
    [groups, folded],
  );
  const dates = useMemo(() => data?.days.map((day) => day.date) ?? [], [data]);
  const chosen = visible.filter((id) => picked.has(id));
  const pickedDay = panelDate ? data?.days.find((day) => day.date === panelDate) : undefined;
  const selectedDay = pickedDay ?? data?.days.find((day) => day.today) ?? data?.days[0];
  const popupRule = popup === null ? undefined : rules.get(popup);
  const editRule = editing === null ? undefined : rules.get(editing);
  const today = data?.today ?? "";

  const range = useMemo(() => {
    if (!selection) return null;
    const r1 = rowIds.indexOf(selection.anchor.id);
    const r2 = rowIds.indexOf(selection.focus.id);
    const d1 = dates.indexOf(selection.anchor.date);
    const d2 = dates.indexOf(selection.focus.date);
    if (r1 < 0 || r2 < 0 || d1 < 0 || d2 < 0) return null;
    const ids = rowIds.slice(Math.min(r1, r2), Math.max(r1, r2) + 1);
    const days = dates.slice(Math.min(d1, d2), Math.max(d1, d2) + 1);
    return { ids: new Set(ids), dates: new Set(days), idList: ids, dateList: days };
  }, [selection, rowIds, dates]);

  const rangePlans = useMemo(() => {
    const out = {} as Record<Action, { changes: CalendarChange[]; live: number; idle: number }>;
    for (const { action } of ACTIONS) {
      const list: CalendarChange[] = [];
      const live = new Set<number>();
      const idle = new Set<number>();
      for (const id of range?.idList ?? []) {
        const rule = rules.get(id);
        for (const date of range?.dateList ?? []) {
          if (date < today) continue;
          const entry = entries.get(`${id}:${date}`);
          if (!entry || changes(action, entry) !== null) continue;
          list.push({ id, day: date, action, note: "", prev: entry.override ?? "clear", prevNote: entry.note });
          if (rule && isLiveKind(kindOf(rule.kind ?? rule.mode))) live.add(id);
          if (rule && !rule.autorun && !rule.runs_once) idle.add(id);
        }
      }
      out[action] = { changes: list, live: live.size, idle: idle.size };
    }
    return out;
  }, [range, rules, entries, today]);

  const cursorCell =
    cursor && rowIds.includes(cursor.id) && dates.includes(cursor.date)
      ? cursor
      : rowIds.length > 0 && dates.length > 0
        ? { id: rowIds[0], date: dates.find((date) => date >= today) ?? dates[0] }
        : null;
  const cursorKey = cursorCell ? `${cursorCell.id}:${cursorCell.date}` : null;

  useEffect(() => {
    function up() {
      if (drag.current?.moved) {
        dragged.current = true;
        window.setTimeout(() => {
          dragged.current = false;
        }, 0);
      }
      drag.current = null;
    }
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
    return () => {
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
    };
  }, []);

  useEffect(() => {
    if (!undo) return;
    const timer = window.setTimeout(() => setUndo(null), UNDO_MS);
    function onKey(event: globalThis.KeyboardEvent) {
      const target = event.target as HTMLElement | null;
      if (target && (target.closest("input, textarea, select, [contenteditable]") || target.closest("dialog"))) return;
      if ((event.metaKey || event.ctrlKey) && !event.shiftKey && event.key.toLowerCase() === "z" && undoButton.current) {
        event.preventDefault();
        undoButton.current.click();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("keydown", onKey);
    };
  }, [undo]);

  function changed(problem?: string) {
    setError(problem ?? null);
    setVersion((value) => value + 1);
    reload();
  }

  async function commit(label: string, list: CalendarChange[]): Promise<boolean> {
    if (list.length === 0) return true;
    try {
      await sendChanges(list);
      setUndo({ label, changes: list });
      changed();
      return true;
    } catch (reason) {
      changed(message(reason, "Couldn't change the calendar."));
      return false;
    }
  }

  async function undoLast() {
    if (!undo) return;
    const last = undo;
    setUndoing(true);
    try {
      await sendChanges(last.changes.map((c) => ({ id: c.id, day: c.day, action: c.prev, note: c.prevNote })));
      setUndo(null);
      changed();
    } catch (reason) {
      changed(message(reason, "Couldn't undo."));
    } finally {
      setUndoing(false);
    }
  }

  function planChanges(action: Action, plan: Plan): CalendarChange[] {
    return plan.flatMap((item) =>
      item.ids.map((id) => {
        const entry = entries.get(`${id}:${item.date}`);
        return { id, day: item.date, action, note: "", prev: entry?.override ?? "clear", prevNote: entry?.note ?? "" };
      }),
    );
  }

  function describe(action: Action, list: CalendarChange[]): string {
    const ids = new Set(list.map((c) => c.id));
    if (list.length === 1) {
      return `${DONE_LABEL[action]} ${rules.get(list[0].id)?.name ?? "strategy"} on ${shortDay(list[0].day)}`;
    }
    return `${DONE_LABEL[action]} ${list.length} dates for ${plural(ids.size)}`;
  }

  async function toggle(cell: Cell) {
    const rule = rules.get(cell.id);
    const entry = entries.get(`${cell.id}:${cell.date}`);
    if (!rule || !entry || !data || cell.date < data.today) return;
    const action = nextAction(entry);
    if (action === undefined) return;
    const act: Action = action ?? "clear";
    const list: CalendarChange[] = [
      { id: rule.id, day: cell.date, action: act, note: "", prev: entry.override ?? "clear", prevNote: entry.note },
    ];
    setPending(`${cell.id}:${cell.date}`);
    await commit(describe(act, list), list);
    setPending(null);
  }

  async function apply(action: Action, plan: Plan) {
    setPending("bulk");
    const list = planChanges(action, plan);
    const ok = await commit(describe(action, list), list);
    setPending(null);
    return ok;
  }

  async function applyRange(action: Action) {
    const plan = rangePlans[action];
    if (plan.changes.length === 0) return;
    if (plan.live > 0 && confirming !== action) {
      setConfirming(action);
      return;
    }
    setConfirming(null);
    setPending("bulk");
    const ok = await commit(describe(action, plan.changes), plan.changes);
    setPending(null);
    if (ok) setSelection(null);
  }

  function select(next: Selection | null) {
    setSelection(next);
    setConfirming(null);
  }

  function focusCell(cell: Cell) {
    setCursor(cell);
    body.current?.querySelector<HTMLElement>(`[data-cell="${cell.id}:${cell.date}"]`)?.focus();
  }

  function onGridPointerDown(event: PointerEvent<HTMLTableSectionElement>) {
    const cell = cellOf(event.target);
    if (!cell || event.button !== 0) return;
    if (event.shiftKey) {
      event.preventDefault();
      return;
    }
    if (event.pointerType === "touch") return;
    drag.current = { anchor: cell, moved: false };
  }

  function onGridPointerOver(event: PointerEvent<HTMLTableSectionElement>) {
    const current = drag.current;
    const cell = cellOf(event.target);
    if (!current || !cell) return;
    if (!current.moved && sameCell(cell, current.anchor)) return;
    current.moved = true;
    select({ anchor: current.anchor, focus: cell });
    setCursor(cell);
  }

  function onGridClick(event: MouseEvent<HTMLTableSectionElement>) {
    const cell = cellOf(event.target);
    if (!cell) return;
    if (dragged.current) {
      dragged.current = false;
      return;
    }
    const from = cursorCell;
    setCursor(cell);
    if (event.shiftKey || selectMode) {
      select({ anchor: selection?.anchor ?? (event.shiftKey && from ? from : cell), focus: cell });
      return;
    }
    if (selection) select(null);
    void toggle(cell);
  }

  function onGridKey(event: KeyboardEvent<HTMLTableSectionElement>) {
    const cell = cellOf(event.target);
    if (!cell) return;
    const r = rowIds.indexOf(cell.id);
    const d = dates.indexOf(cell.date);
    const moves: Record<string, [number, number]> = {
      ArrowUp: [-1, 0],
      ArrowDown: [1, 0],
      ArrowLeft: [0, -1],
      ArrowRight: [0, 1],
      Home: [0, -dates.length],
      End: [0, dates.length],
    };
    const move = moves[event.key];
    if (move && r >= 0 && d >= 0) {
      event.preventDefault();
      const next = {
        id: rowIds[Math.min(rowIds.length - 1, Math.max(0, r + move[0]))],
        date: dates[Math.min(dates.length - 1, Math.max(0, d + move[1]))],
      };
      focusCell(next);
      if (event.shiftKey) select({ anchor: selection?.anchor ?? cell, focus: next });
      else if (selection && !selectMode) select(null);
      return;
    }
    if (event.key === "Escape" && selection) {
      event.preventDefault();
      select(null);
      return;
    }
    const action = KEY_ACTION[event.key.toLowerCase()];
    if (action && !event.metaKey && !event.ctrlKey && !event.altKey) {
      event.preventDefault();
      if (!selection) {
        select({ anchor: cell, focus: cell });
        return;
      }
      void applyRange(action);
    }
  }

  function pick(id: number) {
    const next = new Set(picked);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setPicked(next);
  }

  function pickAll(ids: number[], on: boolean) {
    const next = new Set(picked);
    for (const id of ids) {
      if (on) next.add(id);
      else next.delete(id);
    }
    setPicked(next);
  }

  function shift(by: number) {
    if (!data) return;
    const next = addDays(data.start, by);
    setStart(next === data.today ? null : next);
  }

  function moveDay(by: number) {
    if (!data || !selectedDay) return;
    const next = addDays(selectedDay.date, by);
    if (!data.days.some((day) => day.date === next)) {
      const moved = addDays(data.start, by > 0 ? 7 : -7);
      setStart(moved === data.today ? null : moved);
    }
    setPanelDate(next);
  }

  const rangeDates = (range?.dateList ?? []).filter((date) => date >= today);

  return (
    <>
      <PageHeader
        title="Strategy schedule"
        description="Click a cell to skip or add a day; drag or Shift-click for a range. Click a strategy to open it, or its calendar icon to change its run schedule."
      />
      {schedule.error && <Notice tone="danger">{schedule.error.message}</Notice>}
      {error && <Notice tone="danger">{error}</Notice>}
      {!data ? (
        <Skeleton lines={10} />
      ) : (
        <div className="sc-layout">
          <section className="sc-main" aria-label="Strategy schedule">
            <div className="sc-bar">
              <div className="sc-range">
                <button type="button" className="sc-icon" onClick={() => shift(-7)} aria-label="Earlier">
                  ‹
                </button>
                <button type="button" className="sc-icon" onClick={() => shift(7)} aria-label="Later">
                  ›
                </button>
                <strong>
                  {monthDay.format(asDate(data.days[0].date))} –{" "}
                  {monthDay.format(asDate(data.days[data.days.length - 1].date))}
                </strong>
                {start && (
                  <button type="button" className="sc-link" onClick={() => setStart(null)}>
                    Today
                  </button>
                )}
              </div>
              <div className="sc-bar-end">
                <label className="sc-searchbox">
                  <SearchIcon size={14} />
                  <input
                    className="sc-search"
                    type="search"
                    placeholder="Search"
                    aria-label="Search strategies"
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                  />
                </label>
                <div className="sc-seg" role="radiogroup" aria-label="Weeks shown">
                  {SPANS.map((value) => (
                    <button
                      key={value}
                      type="button"
                      role="radio"
                      aria-checked={span === value}
                      onClick={() => setSpan(value)}
                    >
                      {value / 7}W
                    </button>
                  ))}
                </div>
              </div>
            </div>

            <div className="sc-bar">
              <div className="sc-seg" role="radiogroup" aria-label="Market">
                <button type="button" role="radio" aria-checked={market === "all"} onClick={() => setMarket("all")}>
                  All <span>{data.strategies.length}</span>
                </button>
                {MARKETS.filter((m) => counts.has(m.key)).map((m) => (
                  <button
                    key={m.key}
                    type="button"
                    role="radio"
                    aria-checked={market === m.key}
                    onClick={() => setMarket(m.key)}
                  >
                    {m.label} <span>{counts.get(m.key)}</span>
                  </button>
                ))}
              </div>
              <div className="sc-bar-end">
                <button
                  type="button"
                  className="sc-chip"
                  aria-pressed={autorunOnly}
                  onClick={() => setAutorunOnly(!autorunOnly)}
                >
                  Autorun only
                </button>
                <button
                  type="button"
                  className="sc-chip"
                  aria-pressed={changedOnly}
                  onClick={() => setChangedOnly(!changedOnly)}
                >
                  Changed
                </button>
                <button
                  type="button"
                  className="sc-chip"
                  aria-pressed={selectMode}
                  title="Tap a first and a last cell to pick the days between, then run or skip them together"
                  onClick={() => {
                    setSelectMode(!selectMode);
                    select(null);
                  }}
                >
                  Select range
                </button>
                <Key />
              </div>
            </div>

            {range && (
              <RangeBar
                count={range.idList.length * range.dateList.length}
                strategies={range.idList.length}
                dates={rangeDates}
                plans={{
                  run: { ...rangePlans.run, changes: rangePlans.run.changes.length },
                  skip: { ...rangePlans.skip, changes: rangePlans.skip.changes.length },
                  clear: { ...rangePlans.clear, changes: rangePlans.clear.changes.length },
                }}
                confirming={confirming}
                busy={pending === "bulk"}
                onAction={(action) => void applyRange(action)}
                onClear={() => select(null)}
              />
            )}

            {!range && chosen.length > 0 && (
              <PickBar
                ids={chosen}
                days={data.days.filter((day) => day.date >= data.today)}
                rules={rules}
                entries={entries}
                today={data.today}
                busy={pending === "bulk"}
                onApply={apply}
                onClear={() => setPicked(new Set())}
              />
            )}

            <div className="sc-scroll">
              <table
                className="sc-table"
                data-selecting={selectMode || undefined}
                style={{ "--days": data.days.length } as CSSProperties}
              >
                <thead>
                  <tr>
                    <th className="sc-corner" scope="col">
                      Strategy
                    </th>
                    {data.days.map((day) => {
                      const closed = day.markets.length > 0 && day.markets.every((m) => !m.open);
                      const expiries = day.events.filter((e) => e.kind === "expiry" && !e.minor);
                      const others = day.events.filter((e) => e.kind !== "expiry" && e.kind !== "holiday");
                      const special = others.length > 0 || day.markets.some((m) => m.source === "override");
                      const titles = day.events.filter((e) => !e.minor).map((e) => e.title);
                      return (
                        <th
                          key={day.date}
                          scope="col"
                          className="sc-col"
                          data-today={day.today || undefined}
                          data-selected={selectedDay?.date === day.date || undefined}
                          data-closed={closed || undefined}
                        >
                          <button
                            type="button"
                            onClick={() => setPanelDate(day.date)}
                            title={[
                              fullDay.format(asDate(day.date)),
                              day.today ? "Today" : "",
                              closed ? "Indian markets closed" : "",
                              ...titles,
                            ]
                              .filter(Boolean)
                              .join("\n")}
                          >
                            <span className="sc-wd">{day.weekday.slice(0, 2)}</span>
                            <span className="sc-dn">{dayNumber.format(asDate(day.date))}</span>
                            <span className="sc-marks">
                              {expiries.length > 0 && <i className="sc-mark-expiry" />}
                              {special && <i className="sc-mark-special" />}
                              {closed && <i className="sc-mark-closed" />}
                            </span>
                          </button>
                        </th>
                      );
                    })}
                  </tr>
                </thead>
                <tbody
                  ref={body}
                  onPointerDown={onGridPointerDown}
                  onPointerOver={onGridPointerOver}
                  onClick={onGridClick}
                  onKeyDown={onGridKey}
                >
                  {groups.length === 0 && (
                    <tr>
                      <td className="sc-empty" colSpan={data.days.length + 1}>
                        {data.strategies.length === 0 ? (
                          <>
                            No strategies yet. <Link href="/strategies/new">Create one</Link>.
                          </>
                        ) : (
                          "No strategy matches."
                        )}
                      </td>
                    </tr>
                  )}
                  {groups.map(([label, group]) => (
                    <GroupRows
                      key={label}
                      label={label}
                      group={group}
                      days={data.days}
                      today={data.today}
                      entries={entries}
                      pending={pending}
                      picked={picked}
                      collapsed={folded.has(label)}
                      onCollapse={() => {
                        const next = new Set(folded);
                        if (next.has(label)) next.delete(label);
                        else next.add(label);
                        setFolded(next);
                      }}
                      selectedDay={selectedDay?.date}
                      selectedRule={popupRule?.id ?? editRule?.id}
                      range={range}
                      cursor={cursorKey}
                      nextRun={nextRun}
                      onPick={pick}
                      onPickAll={pickAll}
                      onOpen={(rule) => setPopup(rule.id)}
                      onEdit={(rule) => setEditing(rule.id)}
                    />
                  ))}
                </tbody>
                <tfoot>
                  <tr>
                    <th scope="row" className="sc-corner">
                      Scheduled
                    </th>
                    {data.days.map((day) => (
                      <td
                        key={day.date}
                        className="sc-total"
                        data-selected={selectedDay?.date === day.date || undefined}
                        data-today={day.today || undefined}
                      >
                        {day.entries.filter(
                          (e) => (e.state === "runs" || e.state === "added") && rules.get(e.strategy_id)?.autorun,
                        ).length || ""}
                      </td>
                    ))}
                  </tr>
                </tfoot>
              </table>
            </div>
          </section>

          <aside className="sc-panel" aria-label="Selected day">
            {selectedDay ? (
              <DayPanel
                day={selectedDay}
                rules={rules}
                entries={entries}
                today={data.today}
                editable={selectedDay.date >= data.today}
                onMove={moveDay}
                onApply={apply}
                onUndoOne={(id) => void apply("clear", [{ date: selectedDay.date, ids: [id] }])}
                onOpen={(id) => setPopup(id)}
              />
            ) : null}
          </aside>
        </div>
      )}
      {popupRule && (
        <CalendarStrategyPopup
          key={popupRule.id}
          rule={popupRule}
          version={version}
          onClose={() => setPopup(null)}
          onEditSchedule={() => setEditing(popupRule.id)}
          onCommit={commit}
        />
      )}
      {editRule && (
        <ScheduleDialog
          key={editRule.id}
          rule={editRule}
          onClose={() => setEditing(null)}
          onSaved={(summary, list) => {
            setEditing(null);
            setUndo({ label: summary, changes: list });
            changed();
          }}
        />
      )}
      {undo && (
        <div className="scr-toast" role="status">
          <span>{undo.label}</span>
          {undo.changes.length > 0 && (
            <button type="button" ref={undoButton} onClick={() => void undoLast()} disabled={undoing}>
              {undoing ? "Undoing…" : "Undo"}
            </button>
          )}
          <button type="button" className="scr-toast-close" onClick={() => setUndo(null)} aria-label="Dismiss">
            ×
          </button>
        </div>
      )}
    </>
  );
}
