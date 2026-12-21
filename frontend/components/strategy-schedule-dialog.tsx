"use client";

import { useEffect, useMemo, useState } from "react";

import { ApiError, api, type StrategyKind } from "@/lib/api";

import { ConnDialog } from "./conn-dialog";
import { isLiveKind, KIND_LABEL, kindOf } from "./strategy-badges";
import { Button, Notice, Switch } from "./ui";

export type DayState = "runs" | "added" | "skipped" | "off" | "closed" | "unknown";
export type DayAction = "run" | "skip" | "clear";
export type PlanEntry = {
  strategy_id: number;
  state: DayState;
  reason: string;
  override: "run" | "skip" | null;
  note: string;
};
export type PreviewDay = {
  date: string;
  weekday: string;
  today: boolean;
  current: PlanEntry;
  proposed: PlanEntry;
  was: DayState;
  rule: DayState;
};
export type Preview = {
  strategy_id: number;
  current_rule: string;
  rule: string;
  trading_days_by: string;
  trading_days: number[];
  days: PreviewDay[];
};
export type ScheduleRule = {
  id: number;
  name: string;
  symbol: string;
  segment: string;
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
export type CalendarChange = {
  id: number;
  day: string;
  action: DayAction;
  note: string;
  prev: DayAction;
  prevNote: string;
};

type By = ScheduleRule["trading_days_by"];

export const WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const HORIZONS = [
  { days: 14, label: "2 weeks" },
  { days: 35, label: "5 weeks" },
  { days: 91, label: "13 weeks" },
];
const DTE_CHIPS = [0, 1, 2, 3, 4, 5];
const monthDay = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", timeZone: "UTC" });
const fullDay = new Intl.DateTimeFormat("en-IN", { weekday: "long", day: "numeric", month: "long", timeZone: "UTC" });

export function asDate(iso: string): Date {
  return new Date(`${iso}T00:00:00Z`);
}

export function shortDay(iso: string): string {
  return `${WEEKDAY_NAMES[(asDate(iso).getUTCDay() + 6) % 7]} ${monthDay.format(asDate(iso))}`;
}

export function runsOn(state: DayState): boolean {
  return state === "runs" || state === "added";
}

export function previewPath(id: number, days: number, rule?: { by: By; values: number[] }): string {
  const query = new URLSearchParams({ days: String(days) });
  if (rule) {
    query.set("by", rule.by);
    query.set("values", rule.values.join(","));
  }
  return `/calendar/strategies/${id}/preview?${query.toString()}`;
}

export async function sendChanges(changes: { id: number; day: string; action: DayAction; note: string }[]) {
  const byStrategy = new Map<number, { day: string; action: DayAction; note: string }[]>();
  for (const change of changes) {
    const list = byStrategy.get(change.id) ?? [];
    list.push({ day: change.day, action: change.action, note: change.note });
    byStrategy.set(change.id, list);
  }
  for (const [id, list] of byStrategy) {
    await api(`/calendar/strategies/${id}/days`, { method: "PUT", body: { changes: list } });
  }
}

function sameDays(a: number[], b: number[]): boolean {
  const x = [...new Set(a)].sort((p, q) => p - q);
  const y = [...new Set(b)].sort((p, q) => p - q);
  return x.length === y.length && x.every((value, index) => value === y[index]);
}

function parseDte(text: string): number[] | null {
  const parts = text.split(/[\s,]+/).filter(Boolean);
  if (parts.length === 0) return [];
  const values = parts.map(Number);
  if (values.some((value) => !Number.isInteger(value) || value < 0 || value > 60)) return null;
  return [...new Set(values)].sort((a, b) => a - b);
}

function ruleText(by: By, values: number[]): string {
  if (by === "days") return values.map((d) => WEEKDAY_NAMES[d]).join(", ") || "No weekday";
  if (by === "dte") return `${values.join(", ")} day${values.length === 1 && values[0] === 1 ? "" : "s"} to expiry`;
  return "Every trading day";
}

function dayChange(day: PreviewDay, replace: boolean): DayAction | null {
  if (day.current.override && !replace) return null;
  const wanted = day.rule === "runs" && day.was === "off" ? "run" : day.rule === "off" && day.was === "runs" ? "skip" : "clear";
  const now = day.current.override ?? "clear";
  return wanted === now ? null : wanted;
}

export function ScheduleDialog({
  rule,
  onClose,
  onSaved,
}: {
  rule: ScheduleRule;
  onClose: () => void;
  onSaved: (summary: string, changes: CalendarChange[]) => void;
}) {
  const delta = rule.segment === "DELTA_FO";
  const savedAutorun = rule.autorun_setting ?? !rule.runs_once;
  const running = rule.desired_state === "running" || !rule.editable;
  const live = isLiveKind(kindOf(rule.kind ?? rule.mode));
  const [by, setBy] = useState<By>(rule.trading_days_by);
  const [weekdays, setWeekdays] = useState<number[]>(rule.trading_days_by === "days" ? rule.trading_days : [0, 1, 2, 3, 4]);
  const [dteText, setDteText] = useState(rule.trading_days_by === "dte" ? rule.trading_days.join(", ") : "0");
  const [autorun, setAutorun] = useState(savedAutorun);
  const [horizon, setHorizon] = useState(35);
  const [replace, setReplace] = useState(false);
  const [preview, setPreview] = useState<{ path: string; data: Preview } | null>(null);
  const [loadError, setLoadError] = useState<{ path: string; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const dte = parseDte(dteText);
  const values = by === "days" ? [...weekdays].sort((a, b) => a - b) : by === "dte" ? (dte ?? []) : [];
  const invalid =
    by === "days" && values.length === 0
      ? "Choose at least one weekday."
      : by === "dte" && dte === null
        ? "Use whole numbers from 0 to 60, like 0, 1."
        : by === "dte" && values.length === 0
          ? "Add at least one days-to-expiry value."
          : null;
  const path = invalid ? null : previewPath(rule.id, horizon, { by, values });
  const ruleChanged = by !== rule.trading_days_by || (by !== "all" && !sameDays(values, rule.trading_days));
  const autorunChanged = autorun !== savedAutorun;

  useEffect(() => {
    if (path === null) return;
    let active = true;
    const timer = window.setTimeout(() => {
      api<Preview>(path).then(
        (data) => {
          if (active) setPreview({ path, data });
        },
        (reason: unknown) => {
          if (active) setLoadError({ path, text: reason instanceof ApiError ? reason.message : "Couldn't load the preview." });
        },
      );
    }, 200);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [path]);

  const shown = preview && preview.path === path ? preview.data : null;
  const view = preview?.data ?? null;
  const stale = preview !== null && preview.path !== path;
  const problem = loadError && loadError.path === path ? loadError.text : null;

  const note = `Schedule: ${ruleText(by, values)}`.slice(0, 200);
  const plan: CalendarChange[] = (shown?.days ?? []).flatMap((day) => {
    const action = running ? dayChange(day, replace) : replace && day.current.override ? "clear" : null;
    if (!action) return [];
    const prev: DayAction = day.current.override ?? "clear";
    return [{ id: rule.id, day: day.date, action, note: action === "clear" ? "" : note, prev, prevNote: day.current.note }];
  });

  const result = (day: PreviewDay): DayState => (replace && day.current.override ? day.rule : day.proposed.state);
  const days = view?.days ?? [];
  const now = days.filter((day) => runsOn(day.current.state)).length;
  const then = days.filter((day) => runsOn(result(day))).length;
  const added = days.filter((day) => runsOn(result(day)) && !runsOn(day.current.state)).length;
  const removed = days.filter((day) => !runsOn(result(day)) && runsOn(day.current.state)).length;
  const overrides = days.filter((day) => day.current.override).length;
  const last = days[days.length - 1]?.date;
  const nothing = running ? plan.length === 0 && !autorunChanged : !ruleChanged && !autorunChanged && plan.length === 0;

  async function save() {
    setBusy(true);
    setError(null);
    try {
      if (!running && (ruleChanged || autorunChanged)) {
        await api(`/strategies/${rule.id}`, {
          method: "PUT",
          body: {
            ...(ruleChanged ? { params: { trading_days_by: by, trading_days: values } } : {}),
            ...(autorunChanged ? { autorun } : {}),
          },
        });
      }
      if (plan.length > 0) await sendChanges(plan);
      if (running && autorunChanged) {
        await api(`/strategies/${rule.id}`, { method: "PUT", body: { autorun } });
      }
      const parts = [
        !running && ruleChanged ? `runs on ${ruleText(by, values)}` : null,
        plan.length > 0 ? `${plan.length} date change${plan.length === 1 ? "" : "s"}` : null,
        autorunChanged ? `autorun ${autorun ? "on" : "off"}` : null,
      ].filter(Boolean);
      onSaved(`${rule.name}: ${parts.join(", ")}`, running || !ruleChanged ? plan : []);
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : "Couldn't save the schedule.");
    } finally {
      setBusy(false);
    }
  }

  const weeks = useMemo(() => {
    if (!view || view.days.length === 0) return [];
    const lead = (asDate(view.days[0].date).getUTCDay() + 6) % 7;
    const cells: (PreviewDay | null)[] = [...Array<null>(lead).fill(null), ...view.days];
    const out: (PreviewDay | null)[][] = [];
    for (let index = 0; index < cells.length; index += 7) out.push(cells.slice(index, index + 7));
    return out;
  }, [view]);

  return (
    <ConnDialog label={`Run schedule of ${rule.name}`} size="sm" onClose={onClose}>
      <div className="scr-dialog">
        <header className="scr-dialog-head">
          <h2>Run schedule</h2>
          <p>
            <span className="sc-mode" data-mode={live ? "live" : "paper"}>
              {KIND_LABEL[kindOf(rule.kind ?? rule.mode)]}
            </span>{" "}
            <strong>{rule.name}</strong>
            <span className="sc-muted">
              {" "}
              · {rule.symbol} · {running ? (rule.runs_once ? "running once" : "running") : rule.state}
            </span>
          </p>
        </header>

        <section className="scr-block" aria-label="Runs on">
          <h3>Runs on</h3>
          <div className="sc-seg" role="radiogroup" aria-label="Runs on">
            {(
              [
                ["all", "Every trading day"],
                ["days", "Weekdays"],
                ...(delta ? [] : [["dte", "Days to expiry"]]),
              ] as [By, string][]
            ).map(([value, label]) => (
              <button key={value} type="button" role="radio" aria-checked={by === value} onClick={() => setBy(value)}>
                {label}
              </button>
            ))}
          </div>
          {by === "days" && (
            <div className="scr-chips" role="group" aria-label="Weekdays">
              {WEEKDAY_NAMES.map((name, index) => (
                <button
                  key={name}
                  type="button"
                  className="sc-chip"
                  data-weekend={index > 4 || undefined}
                  aria-pressed={weekdays.includes(index)}
                  onClick={() =>
                    setWeekdays((list) => (list.includes(index) ? list.filter((d) => d !== index) : [...list, index]))
                  }
                  title={index > 4 && !delta ? "Indian markets open on weekends only for special sessions" : undefined}
                >
                  {name}
                </button>
              ))}
              <button type="button" className="sc-link" onClick={() => setWeekdays([0, 1, 2, 3, 4])}>
                Mon–Fri
              </button>
            </div>
          )}
          {by === "dte" && (
            <div className="scr-chips">
              {DTE_CHIPS.map((value) => {
                const on = (dte ?? []).includes(value);
                return (
                  <button
                    key={value}
                    type="button"
                    className="sc-chip"
                    aria-pressed={on}
                    onClick={() => {
                      const list = dte ?? [];
                      setDteText((on ? list.filter((v) => v !== value) : [...list, value]).sort((a, b) => a - b).join(", "));
                    }}
                    title={value === 0 ? "Expiry day" : `${value} trading day${value === 1 ? "" : "s"} before expiry`}
                  >
                    {value === 0 ? "0 · expiry" : value}
                  </button>
                );
              })}
              <label className="sc-field scr-dte">
                <span className="visually-hidden">Trading days to the nearest expiry</span>
                <input value={dteText} onChange={(event) => setDteText(event.target.value)} placeholder="0, 1" inputMode="numeric" />
              </label>
            </div>
          )}
          {invalid && <p className="field-error">{invalid}</p>}
        </section>

        <section className="scr-block" aria-label="Autorun">
          <Switch
            id={`schedule-${rule.id}-autorun`}
            checked={autorun}
            onChange={setAutorun}
            label={autorun ? "Autorun on: every run day until stopped" : "Autorun off: each Start runs one session"}
            description={
              running && autorunChanged
                ? autorun
                  ? "It keeps running on every run day from now on."
                  : "It stops by itself after the current session, or after the next one if today's has ended."
                : running
                  ? "Changes while it runs; it follows within a minute."
                  : "Applies from the next Start: on, it keeps running every run day until you stop it; off, it runs one session and stops. It never starts the strategy by itself."
            }
          />
        </section>

        <section className="scr-block" aria-label="Preview">
          <div className="scr-block-head">
            <h3>Next {HORIZONS.find((item) => item.days === horizon)?.label}</h3>
            <div className="sc-seg" role="radiogroup" aria-label="Weeks previewed">
              {HORIZONS.map((item) => (
                <button
                  key={item.days}
                  type="button"
                  role="radio"
                  aria-checked={horizon === item.days}
                  onClick={() => setHorizon(item.days)}
                >
                  {item.label.replace(" weeks", "W")}
                </button>
              ))}
            </div>
          </div>
          {problem && <Notice tone="danger">{problem}</Notice>}
          {!view && !problem && !invalid && <p className="sc-muted">Loading the preview…</p>}
          {view && (
            <>
              <p className="scr-summary" aria-live="polite">
                {running ? "Runs" : "Would run, once started,"} on <strong>{then}</strong> of the next {days.length} days
                {then !== now && (
                  <span className="sc-muted">
                    {" "}
                    (now {now}
                    {added > 0 && `, +${added}`}
                    {removed > 0 && `, −${removed}`})
                  </span>
                )}
              </p>
              <div className="scr-month" data-stale={stale || undefined} role="grid" aria-label="Preview of the run days">
                <div className="scr-week scr-week-head" role="row">
                  {WEEKDAY_NAMES.map((name) => (
                    <span key={name} role="columnheader">
                      {name.slice(0, 2)}
                    </span>
                  ))}
                </div>
                {weeks.map((week, index) => (
                  <div className="scr-week" role="row" key={index}>
                    {week.map((day, slot) =>
                      day ? (
                        <span
                          key={day.date}
                          role="gridcell"
                          className="scr-day"
                          data-state={result(day)}
                          data-today={day.today || undefined}
                          data-diff={
                            runsOn(result(day)) && !runsOn(day.current.state)
                              ? "gain"
                              : !runsOn(result(day)) && runsOn(day.current.state)
                                ? "loss"
                                : undefined
                          }
                          data-override={day.current.override && !replace ? day.current.override : undefined}
                          title={`${fullDay.format(asDate(day.date))}: ${dayTitle(result(day), day)}`}
                        >
                          {day.date.endsWith("-01") || day === days[0] ? monthDay.format(asDate(day.date)) : asDate(day.date).getUTCDate()}
                        </span>
                      ) : (
                        <span key={`pad-${slot}`} className="scr-day" data-pad="" />
                      ),
                    )}
                  </div>
                ))}
              </div>
              <ul className="scr-key">
                <li>
                  <i className="scr-day" data-state="runs" /> Runs
                </li>
                <li>
                  <i className="scr-day" data-state="runs" data-diff="gain" /> Newly runs
                </li>
                <li>
                  <i className="scr-day" data-state="off" data-diff="loss" /> No longer runs
                </li>
                <li>
                  <i className="scr-day" data-state="skipped" /> Skipped date
                </li>
                <li>
                  <i className="scr-day" data-state="closed" /> Market closed
                </li>
              </ul>
            </>
          )}
          {overrides > 0 && (
            <label className="scr-check">
              <input type="checkbox" checked={replace} onChange={(event) => setReplace(event.target.checked)} />
              <span>
                Also replace the {overrides} date change{overrides === 1 ? "" : "s"} already set in these weeks
                <span className="sc-muted"> (otherwise they stay as they are)</span>
              </span>
            </label>
          )}
        </section>

        {running ? (
          <p className="sc-callout">
            {rule.name} is running, so its saved run days ({rule.rule}) are locked. The new days are applied as date
            changes on the calendar{last ? ` through ${shortDay(last)}` : ""}
            {plan.length > 0
              ? `: ${plan.filter((c) => c.action === "run").length} added, ${plan.filter((c) => c.action === "skip").length} skipped${plan.some((c) => c.action === "clear") ? `, ${plan.filter((c) => c.action === "clear").length} back to the rule` : ""}.`
              : "."}{" "}
            After that it follows its saved run days again; stop it to change those. A day it has already begun
            isn&apos;t affected. Open legs are never touched.
          </p>
        ) : (
          <p className="sc-muted scr-note">
            Saves the strategy&apos;s run days{ruleChanged ? ` as ${ruleText(by, values)}` : ""}. It uses them from its next
            start.
          </p>
        )}
        {live && (ruleChanged || autorunChanged) && (
          <p className="scr-live">Live strategy: it places real orders on the days it runs.</p>
        )}
        {error && <Notice tone="danger">{error}</Notice>}

        <div className="scr-actions">
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button
            variant="primary"
            onClick={() => void save()}
            disabled={Boolean(invalid) || nothing || (!shown && (ruleChanged || replace))}
            busy={busy}
            busyLabel="Saving…"
          >
            {running
              ? plan.length > 0
                ? `Apply ${plan.length} date change${plan.length === 1 ? "" : "s"}${autorunChanged ? " and autorun" : ""}`
                : "Save autorun"
              : "Save schedule"}
          </Button>
        </div>
      </div>
    </ConnDialog>
  );
}

function dayTitle(state: DayState, day: PreviewDay): string {
  const label: Record<DayState, string> = {
    runs: "runs",
    added: "added for this date",
    skipped: "skipped for this date",
    off: "not a run day",
    closed: "market closed",
    unknown: "days to expiry not known",
  };
  const before = runsOn(day.current.state) === runsOn(state) ? "" : ` (now: ${label[day.current.state]})`;
  return `${label[state]}${before}${day.current.note ? ` · ${day.current.note}` : ""}`;
}
