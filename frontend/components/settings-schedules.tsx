"use client";

import { useState, type FormEvent } from "react";

import { ApiError, api, toApiError, type Schedules } from "@/lib/api";
import { formatIstMoment } from "@/lib/format";
import { useApi } from "@/lib/use-api";

import { FormAlert } from "./form-alert";
import { Button, Card, Notice, Skeleton } from "./ui";

const HHMM = /^([01]\d|2[0-3]):[0-5]\d$/;

export function SchedulesCard() {
  const schedules = useApi<Schedules>("/settings/schedules");
  return (
    <Card
      title="Schedules"
      description="Daily jobs, in IST. Account login times are on each account's page."
    >
      {schedules.error && <Notice tone="danger">{schedules.error.message}</Notice>}
      {schedules.data ? (
        <SchedulesForm
          initial={schedules.data}
          onSaved={schedules.setData}
          onRecheck={schedules.reload}
        />
      ) : (
        !schedules.error && <Skeleton lines={4} />
      )}
    </Card>
  );
}

function SchedulesForm({
  initial,
  onSaved,
  onRecheck,
}: {
  initial: Schedules;
  onSaved: (value: Schedules) => void;
  onRecheck: () => void;
}) {
  const [times, setTimes] = useState<Record<string, string>>(
    Object.fromEntries(initial.jobs.map((job) => [job.key, job.time])),
  );
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);
  const scheduler = initial.scheduler;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    setSaved(false);
    const local: Record<string, string> = {};
    for (const [key, value] of Object.entries(times)) {
      if (!HHMM.test(value.trim())) local[key] = "Use a 24-hour IST time like 08:15.";
    }
    setErrors(local);
    if (Object.keys(local).length > 0) return;
    setSaving(true);
    try {
      const result = await api<Schedules>("/settings/schedules", {
        method: "PUT",
        body: { times: Object.fromEntries(Object.entries(times).map(([k, v]) => [k, v.trim()])) },
      });
      setSaved(true);
      onSaved(result);
      if (!result.scheduler.in_sync) setTimeout(onRecheck, 1500);
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      if (apiError && Object.keys(apiError.fields).length > 0) setErrors(apiError.fields);
      else setFailure(toApiError(error, "Couldn't save the schedules. Try again.").message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="form" onSubmit={submit} noValidate>
      {failure && <FormAlert>{failure}</FormAlert>}
      <ul className="schedule-list">
        {initial.jobs.map((job) => (
          <li key={job.key} className="schedule-row">
            <div className="schedule-text">
              <label htmlFor={`schedule-${job.key}`} className="cell-title">
                {job.label}
              </label>
              <span className="cell-meta">{job.description}</span>
              {errors[job.key] && <span className="field-error">{errors[job.key]}</span>}
            </div>
            <div className="schedule-time">
              <input
                id={`schedule-${job.key}`}
                className="time-input"
                inputMode="numeric"
                placeholder={job.default}
                value={times[job.key] ?? ""}
                aria-invalid={errors[job.key] ? true : undefined}
                onChange={(event) => setTimes((current) => ({ ...current, [job.key]: event.target.value }))}
              />
              <span className="cell-meta">
                {job.next_run ? `Next ${formatIstMoment(job.next_run)}` : `Default ${job.default}`}
              </span>
            </div>
          </li>
        ))}
      </ul>
      {!scheduler.reachable ? (
        <Notice tone="warning">
          The scheduler isn&apos;t answering right now. Saved times are used as soon as it&apos;s back.
        </Notice>
      ) : (
        saved &&
        (scheduler.in_sync ? (
          <Notice tone="success">Saved. The scheduler is using the new times.</Notice>
        ) : (
          <Notice tone="info">Saved. Waiting for the scheduler to pick up the new times…</Notice>
        ))
      )}
      <div className="form-actions form-actions-start">
        <Button variant="primary" type="submit" busy={saving} busyLabel="Saving…">
          Save schedules
        </Button>
      </div>
    </form>
  );
}
