"use client";

import { useState } from "react";

import { ApiError, api, toApiError, type AccountLimits, type CountFrom } from "@/lib/api";
import { formatMoney } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";

import { TextField } from "./text-field";
import { Button, Card, Notice, Skeleton } from "./ui";

const POLL_MS = 5000;

export const LIMIT_NAMES = { max_loss: "max loss", max_profit: "max target" } as const;

type Draft = { max_loss: string; max_profit: string; count_from: CountFrom };

const COUNTS: { value: CountFrom; title: string; help: string }[] = [
  {
    value: "today",
    title: "Today's move only",
    help: "Counts from the previous day's closing price. What it made or lost on earlier days doesn't count.",
  },
  {
    value: "entry",
    title: "From entry",
    help: "Counts everything since you entered, so an old loss or profit can reach the limit today.",
  },
];

const shown = (value: number | null) => (value === null ? "" : String(value));
const parsed = (value: string) => {
  const text = value.replace(/[,\s₹$]/g, "");
  return text === "" ? null : Number(text);
};

export function AccountLimitsCard({ accountId, onChange }: { accountId: number; onChange: () => void }) {
  const limits = useApi<AccountLimits>(`/accounts/${accountId}/limits`);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState<"save" | "resume" | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [message, setMessage] = useState<{ tone: "success" | "danger"; text: string } | null>(null);
  usePolling(limits.reload, POLL_MS);

  const data = limits.data;
  const saved: Draft = {
    max_loss: shown(data?.max_loss ?? null),
    max_profit: shown(data?.max_profit ?? null),
    count_from: data?.count_from ?? "today",
  };
  const values = draft ?? saved;
  const changed =
    parsed(values.max_loss) !== (data?.max_loss ?? null) ||
    parsed(values.max_profit) !== (data?.max_profit ?? null) ||
    values.count_from !== saved.count_from;
  const counted = values.count_from === "entry" ? data?.pnl_entry : data?.pnl_today;
  const money = (value: number) => formatMoney(String(value), data?.currency ?? "INR");
  const symbol = data?.currency === "USD" ? "$" : "₹";

  async function run(kind: "save" | "resume") {
    setErrors({});
    setMessage(null);
    const amounts = { max_loss: parsed(values.max_loss), max_profit: parsed(values.max_profit) };
    const body = { ...amounts, count_from: values.count_from };
    if (kind === "save") {
      const wrong = Object.entries(amounts).filter(([, value]) => value !== null && !(value > 0));
      if (wrong.length > 0) {
        setErrors(
          Object.fromEntries(wrong.map(([name]) => [name, "Enter an amount above 0, or leave it empty for no limit."])),
        );
        return;
      }
    }
    setBusy(kind);
    try {
      limits.setData(
        kind === "save"
          ? await api<AccountLimits>(`/accounts/${accountId}/limits`, { method: "PUT", body })
          : await api<AccountLimits>(`/accounts/${accountId}/limits/resume`, { method: "POST" }),
      );
      if (kind === "save") setDraft(null);
      setMessage({
        tone: "success",
        text:
          kind === "save"
            ? "Saved."
            : "Strategies can enter on this account again.",
      });
      onChange();
    } catch (error) {
      if (error instanceof ApiError && Object.keys(error.fields).length > 0) setErrors(error.fields);
      else setMessage({ tone: "danger", text: toApiError(error).message });
    } finally {
      setBusy(null);
    }
  }

  return (
    <Card
      title="Max loss and target for the day"
      description="When this account's strategy P&L reaches either amount, Volrix cancels its open entries, exits every strategy position at market, and lets no strategy enter here until the next day. Strategies keep running on their other accounts."
    >
      {limits.error && !data && <Notice tone="danger">{limits.error.message}</Notice>}
      {!data && !limits.error && <Skeleton lines={3} />}
      {data && (
        <>
          {data.hit && (
            <Notice
              tone="warning"
              title={data.closing ? `Hit its ${LIMIT_NAMES[data.hit.kind]}: closing positions` : `Stopped for the day by its ${LIMIT_NAMES[data.hit.kind]}`}
            >
              {data.hit.count_from === "entry" ? "P&L from entry" : "Today's P&L"} was {money(data.hit.pnl)} against {money(data.hit.limit)}.{" "}
              {data.closing
                ? "Exits are going out. A position whose market is closed is exited when it opens."
                : "To trade here again today, raise or remove the limit, then resume."}
            </Notice>
          )}
          {!data.watching && (
            <Notice tone="warning">The leg handler isn&apos;t answering, so the limits aren&apos;t being watched right now.</Notice>
          )}
          {data.watching && data.pnl === null && (
            <Notice tone="warning">
              A price is missing for an open position, so the limits can&apos;t be checked until it arrives.
            </Notice>
          )}
          {values.count_from === "today" && data.estimated.length > 0 && (
            <Notice tone="warning">
              No previous closing price was found for {data.estimated.join(", ")}. Today&apos;s move there counts from
              the first price Volrix had today.
            </Notice>
          )}
          <p>
            P&amp;L counted now: <strong className="mono">{counted == null ? "—" : money(counted)}</strong>
          </p>
          <div className="connect-grid">
            {(["max_loss", "max_profit"] as const).map((name) => (
              <TextField
                key={name}
                id={`limit-${name}`}
                label={`${name === "max_loss" ? "Max loss" : "Max target"} (${symbol})`}
                inputMode="decimal"
                placeholder="No limit"
                value={values[name]}
                onChange={(event) => setDraft({ ...values, [name]: event.target.value })}
                error={errors[name]}
              />
            ))}
          </div>
          <div className="field">
            <span className="field-label" id="limit-count-label">Positions held since an earlier day</span>
            <div className="choice-grid route-grid" role="radiogroup" aria-labelledby="limit-count-label">
              {COUNTS.map((item) => (
                <button
                  key={item.value}
                  type="button"
                  role="radio"
                  aria-checked={values.count_from === item.value}
                  className="choice choice-stacked"
                  onClick={() => setDraft({ ...values, count_from: item.value })}
                >
                  <span className="choice-title">{item.title}</span>
                  <span className="choice-help">{item.help}</span>
                </button>
              ))}
            </div>
          </div>
          <p className="field-hint">
            Counts every strategy on this account, open and booked, before charges. Positions opened today count from
            entry. When a limit is hit, positional trades are closed too. Orders you place by hand aren&apos;t counted or closed. The final P&amp;L can
            pass the limit, because the exits fill at market.
          </p>
          {message && <Notice tone={message.tone}>{message.text}</Notice>}
          <div className="button-row">
            <Button
              variant="primary"
              onClick={() => run("save")}
              busy={busy === "save"}
              busyLabel="Saving…"
              disabled={!changed || busy !== null}
            >
              Save limits
            </Button>
            {changed && (
              <Button variant="ghost" onClick={() => setDraft(null)} disabled={busy !== null}>
                Undo changes
              </Button>
            )}
            {data.hit && (
              <Button
                onClick={() => run("resume")}
                busy={busy === "resume"}
                busyLabel="Resuming…"
                disabled={busy !== null || data.closing || changed}
              >
                Resume today
              </Button>
            )}
          </div>
        </>
      )}
    </Card>
  );
}
