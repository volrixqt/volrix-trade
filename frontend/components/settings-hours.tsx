"use client";

import { useState, type FormEvent } from "react";

import {
  ApiError,
  api,
  toApiError,
  type HoursTemplate,
  type MarketHours,
  type MarketSession,
  type SegmentHours,
} from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { FormAlert } from "./form-alert";
import { Button, Card, Notice, Skeleton } from "./ui";

type Draft = { preOpen: { start: string; end: string } | null; sessions: HoursTemplate[] };

function draftOf(hours: { pre_open: MarketSession | null; sessions: HoursTemplate[] }): Draft {
  return {
    preOpen: hours.pre_open ? { start: hours.pre_open.start, end: hours.pre_open.end } : null,
    sessions: hours.sessions.map((s) => ({ ...s })),
  };
}

function sessionLabel(segment: string, name: string): string {
  if (name === "session") return "Session";
  if (segment === "MCX_FO") return name === "morning" ? "Morning" : "Evening";
  return name.charAt(0).toUpperCase() + name.slice(1);
}

export function MarketHoursCard() {
  const hours = useApi<MarketHours>("/calendar/hours");
  return (
    <Card
      title="Market hours"
      description="Default Mon–Fri sessions, in IST. Single days change on the Calendar page."
    >
      {hours.error && <Notice tone="danger">{hours.error.message}</Notice>}
      {hours.data ? <HoursForm initial={hours.data} onSaved={hours.setData} /> : !hours.error && <Skeleton lines={6} />}
    </Card>
  );
}

function HoursForm({ initial, onSaved }: { initial: MarketHours; onSaved: (value: MarketHours) => void }) {
  const [drafts, setDrafts] = useState<Record<string, Draft>>(
    Object.fromEntries(initial.segments.map((s) => [s.segment, draftOf(s)])),
  );
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);

  function change(segment: string, next: Draft) {
    setSaved(false);
    setDrafts((current) => ({ ...current, [segment]: next }));
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrors({});
    setFailure(null);
    setSaved(false);
    setSaving(true);
    const body = {
      segments: Object.fromEntries(
        Object.entries(drafts).map(([segment, draft]) => [
          segment,
          {
            pre_open: draft.preOpen,
            sessions: draft.sessions.map((s) => ({
              name: s.name,
              start: s.start.trim(),
              end: s.auto_close ? null : (s.end ?? "").trim(),
              auto_close: s.auto_close,
            })),
          },
        ]),
      ),
    };
    try {
      const result = await api<MarketHours>("/calendar/hours", { method: "PUT", body });
      onSaved(result);
      setDrafts(Object.fromEntries(result.segments.map((s) => [s.segment, draftOf(s)])));
      setSaved(true);
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      if (apiError && Object.keys(apiError.fields).length > 0) setErrors(apiError.fields);
      else setFailure(toApiError(error, "Couldn't save the market hours. Try again.").message);
    } finally {
      setSaving(false);
    }
  }

  const segments = [...initial.segments].sort(
    (left, right) => Number(left.segment === "MCX_FO") - Number(right.segment === "MCX_FO"),
  );

  return (
    <form className="form" onSubmit={submit} noValidate>
      {failure && <FormAlert>{failure}</FormAlert>}
      <div className="hours-list">
        {segments.map((segment) => (
          <SegmentEditor
            key={segment.segment}
            segment={segment}
            draft={drafts[segment.segment]}
            error={errors[segment.segment]}
            mcxClose={initial.mcx_close_today}
            onChange={(next) => change(segment.segment, next)}
          />
        ))}
      </div>
      {saved && <Notice tone="success">Saved. Every service uses the new hours now.</Notice>}
      <div className="form-actions form-actions-start">
        <Button variant="primary" type="submit" busy={saving} busyLabel="Saving…">
          Save market hours
        </Button>
      </div>
    </form>
  );
}

function SegmentEditor({
  segment,
  draft,
  error,
  mcxClose,
  onChange,
}: {
  segment: SegmentHours;
  draft: Draft;
  error?: string;
  mcxClose: string;
  onChange: (draft: Draft) => void;
}) {
  const id = segment.segment.toLowerCase();
  const isDefault = JSON.stringify(draft) === JSON.stringify(draftOf(segment.default));

  function setSession(index: number, patch: Partial<HoursTemplate>) {
    onChange({ ...draft, sessions: draft.sessions.map((s, i) => (i === index ? { ...s, ...patch } : s)) });
  }

  return (
    <fieldset className="hours-segment" aria-invalid={error ? true : undefined}>
      <legend className="hours-title">
        <span className="cell-title">{segment.name}</span>
        {!isDefault && (
          <button type="button" className="link-button" onClick={() => onChange(draftOf(segment.default))}>
            Reset to default
          </button>
        )}
      </legend>
      <div className="hours-grid">
        {draft.preOpen && (
          <div className="hours-row">
            <span className="hours-label">Pre-open</span>
            <input
              aria-label={`${segment.name} pre-open start`}
              className="time-input"
              inputMode="numeric"
              value={draft.preOpen.start}
              onChange={(event) => onChange({ ...draft, preOpen: { ...draft.preOpen!, start: event.target.value } })}
            />
            <span aria-hidden="true">–</span>
            <input
              aria-label={`${segment.name} pre-open end`}
              className="time-input"
              inputMode="numeric"
              value={draft.preOpen.end}
              onChange={(event) => onChange({ ...draft, preOpen: { ...draft.preOpen!, end: event.target.value } })}
            />
          </div>
        )}
        {draft.sessions.map((session, index) => (
          <div className="hours-row" key={`${id}-${index}`}>
            <span className="hours-label">{sessionLabel(segment.segment, session.name)}</span>
            <input
              aria-label={`${segment.name} ${session.name} start`}
              className="time-input"
              inputMode="numeric"
              value={session.start}
              onChange={(event) => setSession(index, { start: event.target.value })}
            />
            <span aria-hidden="true">–</span>
            {session.auto_close ? (
              <span className="hours-auto">MCX close ({mcxClose} today)</span>
            ) : (
              <input
                aria-label={`${segment.name} ${session.name} end`}
                className="time-input"
                inputMode="numeric"
                value={session.end ?? ""}
                onChange={(event) => setSession(index, { end: event.target.value })}
              />
            )}
            {segment.segment === "MCX_FO" && index === draft.sessions.length - 1 && (
              <label className="hours-check">
                <input
                  type="checkbox"
                  checked={session.auto_close}
                  onChange={(event) =>
                    setSession(index, {
                      auto_close: event.target.checked,
                      end: event.target.checked ? null : (session.end ?? mcxClose),
                    })
                  }
                />
                Close at 23:30 while the US is on daylight-saving time, 23:55 otherwise
              </label>
            )}
          </div>
        ))}
      </div>
      {error && <p className="field-error">{error}</p>}
    </fieldset>
  );
}
