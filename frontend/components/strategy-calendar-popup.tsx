"use client";

import { useState } from "react";

import { useApi } from "@/lib/use-api";

import { CalendarIcon } from "./icons";
import { ConnDialog } from "./conn-dialog";
import { isLiveKind, kindOf } from "./strategy-badges";
import { StrategyDetailView } from "./strategy-detail";
import {
  previewPath,
  runsOn,
  shortDay,
  WEEKDAY_NAMES,
  type CalendarChange,
  type DayAction,
  type Preview,
  type PreviewDay,
  type ScheduleRule,
} from "./strategy-schedule-dialog";
import { Button, Notice } from "./ui";

const STRIP_DAYS = 21;
const STATE_TEXT: Record<string, string> = {
  runs: "Runs",
  added: "Added for this date",
  skipped: "Skipped for this date",
  off: "Not a run day",
  closed: "Market closed",
  unknown: "Days to expiry not known",
};

function toggleFor(day: PreviewDay): DayAction | undefined {
  const entry = day.current;
  if (entry.override) return "clear";
  if (entry.state === "runs" || entry.state === "unknown") return "skip";
  if (entry.state === "off") return "run";
  return undefined;
}

export function CalendarStrategyPopup({
  rule,
  version,
  onClose,
  onEditSchedule,
  onCommit,
}: {
  rule: ScheduleRule;
  version: number;
  onClose: () => void;
  onEditSchedule: () => void;
  onCommit: (label: string, changes: CalendarChange[]) => Promise<boolean>;
}) {
  const preview = useApi<Preview>(`${previewPath(rule.id, STRIP_DAYS)}&v=${version}`);
  const [confirm, setConfirm] = useState<DayAction | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const armed = rule.autorun || Boolean(rule.runs_once);
  const live = isLiveKind(kindOf(rule.kind ?? rule.mode));
  const days = preview.data?.days ?? [];
  const today = days.find((day) => day.today);
  const next = days.find((day) => runsOn(day.current.state));
  const changes = days.filter((day) => day.current.override);
  const todayAction = today ? toggleFor(today) : undefined;

  async function change(day: PreviewDay, action: DayAction) {
    setBusy(day.date);
    const verb = action === "skip" ? "Skipped" : action === "run" ? "Added" : "Back to its run days:";
    await onCommit(`${verb} ${rule.name} on ${shortDay(day.date)}`, [
      {
        id: rule.id,
        day: day.date,
        action,
        note: "",
        prev: day.current.override ?? "clear",
        prevNote: day.current.note,
      },
    ]);
    setBusy(null);
    setConfirm(null);
  }

  return (
    <ConnDialog label={rule.name} size="xl" onClose={onClose}>
      <div className="strategy-area strat-popup">
        <section className="scr-pop" aria-label="On the calendar">
          <div className="scr-pop-head">
            <div>
              <h3>
                <CalendarIcon size={15} /> On the calendar
              </h3>
              <p className="sc-muted">
                {rule.rule} ·{" "}
                {rule.autorun
                  ? "autorun on, armed"
                  : rule.runs_once
                    ? "running once, then it stops"
                    : rule.autorun_setting === false
                      ? "autorun off, not running"
                      : "not running"}
                {next && armed && (
                  <>
                    {" "}
                    · next run <strong>{next.today ? "today" : shortDay(next.date)}</strong>
                  </>
                )}
              </p>
            </div>
            <Button size="sm" onClick={onEditSchedule}>
              Edit schedule…
            </Button>
          </div>
          {preview.error && <Notice tone="danger">{preview.error.message}</Notice>}
          {!armed && (
            <p className="sc-callout">
              The calendar starts nothing by itself: start the strategy below for it to run on these days.
            </p>
          )}
          <ol className="scr-strip" aria-label={`Next ${STRIP_DAYS} days`}>
            {days.map((day) => {
              const action = toggleFor(day);
              const hint =
                action === "skip"
                  ? "click to skip"
                  : action === "run"
                    ? "click to run on this date"
                    : action === "clear"
                      ? "click to undo the change"
                      : "";
              return (
                <li key={day.date}>
                  <button
                    type="button"
                    className="scr-strip-day"
                    data-state={day.current.state}
                    data-today={day.today || undefined}
                    data-next={next?.date === day.date && armed ? "" : undefined}
                    disabled={action === undefined || busy !== null}
                    aria-busy={busy === day.date || undefined}
                    title={`${shortDay(day.date)}: ${STATE_TEXT[day.current.state]}${
                      day.current.state === "runs" ? "" : ` (${day.current.reason})`
                    }${day.current.note ? ` · ${day.current.note}` : ""}${hint ? `. ${hint}` : ""}`}
                    onClick={() => action && void change(day, action)}
                  >
                    <span>{WEEKDAY_NAMES[(new Date(`${day.date}T00:00:00Z`).getUTCDay() + 6) % 7].slice(0, 2)}</span>
                    <strong>{Number(day.date.slice(8))}</strong>
                    <i aria-hidden="true" />
                  </button>
                </li>
              );
            })}
          </ol>
          {today && (todayAction === "skip" || todayAction === "run") && (
            <div className="scr-today">
              {confirm === todayAction ? (
                <>
                  <span>
                    {todayAction === "skip"
                      ? `Skip today for ${rule.name}? If it has already begun today it keeps trading today; the skip applies from its next start of a day. Open legs aren't touched.`
                      : `Run ${rule.name} today? Its market must be open${armed ? "" : ", and it must be started"}.`}
                    {live && " It's live: real orders."}
                  </span>
                  <span className="scr-today-actions">
                    <Button size="sm" variant="ghost" onClick={() => setConfirm(null)}>
                      Cancel
                    </Button>
                    <Button
                      size="sm"
                      variant={todayAction === "skip" ? "danger" : "primary"}
                      busy={busy === today.date}
                      onClick={() => void change(today, todayAction)}
                    >
                      {todayAction === "skip" ? "Skip today" : "Run today"}
                    </Button>
                  </span>
                </>
              ) : (
                <Button size="sm" variant="ghost" onClick={() => setConfirm(todayAction)}>
                  {todayAction === "skip" ? "Skip today…" : "Run today…"}
                </Button>
              )}
            </div>
          )}
          {changes.length > 0 && (
            <ul className="sc-rows scr-pop-changes">
              {changes.map((day) => (
                <li key={day.date}>
                  <span>
                    {shortDay(day.date)} · {day.current.override === "skip" ? "skipped" : "added"}
                    {day.current.state === "closed" && <span className="scr-warn"> · market closed, no effect</span>}
                    {day.current.note && <span className="sc-muted"> · {day.current.note}</span>}
                  </span>
                  <button
                    type="button"
                    className="sc-link"
                    disabled={busy !== null}
                    onClick={() => void change(day, "clear")}
                  >
                    Undo
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
        <StrategyDetailView strategyId={rule.id} popup />
      </div>
    </ConnDialog>
  );
}
