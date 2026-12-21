"use client";

import { useState, type FormEvent } from "react";

import { ApiError, api, toApiError, type PositionCheckSettings } from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { FormAlert } from "./form-alert";
import { Button, Card, Notice, Skeleton, Switch } from "./ui";

type NumberKey = Exclude<keyof PositionCheckSettings, "enabled">;

type NumberField = { key: NumberKey; label: string; hint: string; min: number; max: number };

const NUMBERS: NumberField[] = [
  {
    key: "every_seconds",
    label: "Check every (seconds)",
    hint: "How often each account holding a leg has its broker positions read. 5 to 300; default 12.",
    min: 5,
    max: 300,
  },
  {
    key: "reads",
    label: "Differing reads before an alert",
    hint: "Reads in a row that must disagree with the legs before the critical alert. 1 to 10; default 2.",
    min: 1,
    max: 10,
  },
  {
    key: "settle_seconds",
    label: "Wait after one of our fills (seconds)",
    hint: "No check for an instrument this long after one of our orders there fills or ends, while the broker catches up. 0 to 120; default 10.",
    min: 0,
    max: 120,
  },
  {
    key: "max_age_seconds",
    label: "Reuse a positions read up to (seconds)",
    hint: "A read this recent (from the dashboard or a book) is used instead of asking the broker again. 0 always asks. 0 to 60; default 5.",
    min: 0,
    max: 60,
  },
  {
    key: "unreadable_reads",
    label: "Warn when an account can't be read for (reads in a row)",
    hint: "Reads that fail in a row (logged out, refused, the engine not answering) before a warning that the account can't be checked; one info update when reads work again. 1 to 60; default 5.",
    min: 1,
    max: 60,
  },
];

export function PositionCheckCard() {
  const settings = useApi<PositionCheckSettings>("/settings/position-check");
  return (
    <Card
      title="Position check"
      description="The leg handler compares each account's net position at the broker with what its legs hold and raises a critical alert when they differ. It only alerts: nothing is cancelled or marked flat. Changes apply at once."
    >
      {settings.error && <Notice tone="danger">{settings.error.message}</Notice>}
      {settings.data ? (
        <PositionCheckForm initial={settings.data} onSaved={settings.setData} />
      ) : (
        !settings.error && <Skeleton lines={5} />
      )}
    </Card>
  );
}

function PositionCheckForm({
  initial,
  onSaved,
}: {
  initial: PositionCheckSettings;
  onSaved: (value: PositionCheckSettings) => void;
}) {
  const [enabled, setEnabled] = useState(initial.enabled);
  const [numbers, setNumbers] = useState<Record<NumberKey, string>>(
    Object.fromEntries(NUMBERS.map((item) => [item.key, String(initial[item.key])])) as Record<NumberKey, string>,
  );
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    setSaved(false);
    const local: Record<string, string> = {};
    const parsed: Partial<Record<NumberKey, number>> = {};
    for (const item of NUMBERS) {
      const text = numbers[item.key].trim();
      const number = Number(text);
      if (!/^\d+$/.test(text) || number < item.min || number > item.max) {
        local[item.key] = `Use a whole number from ${item.min} to ${item.max}.`;
      } else {
        parsed[item.key] = number;
      }
    }
    setErrors(local);
    if (Object.keys(local).length > 0) return;
    setSaving(true);
    try {
      const result = await api<PositionCheckSettings>("/settings/position-check", {
        method: "PUT",
        body: { enabled, ...parsed },
      });
      setEnabled(result.enabled);
      onSaved(result);
      setSaved(true);
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      if (apiError && Object.keys(apiError.fields).length > 0) setErrors(apiError.fields);
      else setFailure(toApiError(error, "Couldn't save the position check. Try again.").message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="form" onSubmit={submit} noValidate>
      {failure && <FormAlert>{failure}</FormAlert>}
      <Switch
        id="position-check-enabled"
        checked={enabled}
        onChange={setEnabled}
        label="Check positions at the broker"
        description="Off stops the reads and clears any broker-differs flag on the legs."
      />
      {errors.enabled && <p className="field-error">{errors.enabled}</p>}
      {NUMBERS.map((item) => (
        <div key={item.key} className="field field-narrow-number">
          <label htmlFor={`position-check-${item.key}`}>{item.label}</label>
          <input
            id={`position-check-${item.key}`}
            inputMode="numeric"
            value={numbers[item.key]}
            disabled={!enabled}
            aria-invalid={errors[item.key] ? true : undefined}
            onChange={(event) => setNumbers((current) => ({ ...current, [item.key]: event.target.value }))}
          />
          <p className="field-hint">{item.hint}</p>
          {errors[item.key] && <p className="field-error">{errors[item.key]}</p>}
        </div>
      ))}
      {saved && <Notice tone="success">Saved. The leg handler uses the new settings at once.</Notice>}
      <div className="form-actions form-actions-start">
        <Button variant="primary" type="submit" busy={saving} busyLabel="Saving…">
          Save position check
        </Button>
      </div>
    </form>
  );
}
