"use client";

import { useState } from "react";

import { ApiError, api, toApiError, type AccountLimits, type CountFrom, type LimitHit } from "@/lib/api";
import { formatMoney } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";

import { TextField } from "./text-field";
import { Button, Card, Notice, Skeleton } from "./ui";

const POLL_MS = 5000;

const LIMITS = ["max_loss", "max_profit"] as const;
const MOVED = ["today_stop", "today_target"] as const;
const AMOUNTS = [...LIMITS, ...MOVED] as const;

type Amount = (typeof AMOUNTS)[number];
type Draft = Record<Amount, string> & { count_from: CountFrom; currency: string };

const LABELS: Record<Amount, string> = {
  max_loss: "Max loss",
  max_profit: "Max target",
  today_stop: "Stop if P&L falls to",
  today_target: "Close if P&L rises to",
};

function hitName(hit: LimitHit) {
  if (hit.moved) return hit.kind === "max_loss" ? "moved stop" : "moved target";
  return hit.kind === "max_loss" ? "max loss" : "max target";
}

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
  const text = value.replace(/[,\s₹$]/g, "").replace(/^[−–]/, "-");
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
    today_stop: shown(data?.today_stop ?? null),
    today_target: shown(data?.today_target ?? null),
    count_from: data?.count_from ?? "today",
    currency: data?.currency ?? "INR",
  };
  const values = draft ?? saved;
  const changed =
    AMOUNTS.some((name) => parsed(values[name]) !== (data?.[name] ?? null)) ||
    values.count_from !== saved.count_from;
  const counted = values.count_from === "entry" ? data?.pnl_entry : data?.pnl_today;
  const money = (value: number, currency: string) => formatMoney(String(value), currency);
  const symbol = values.currency === "USD" ? "$" : "₹";

  function movedHint(name: (typeof MOVED)[number]) {
    const value = parsed(values[name]);
    const stop = name === "today_stop";
    if (value === null || !Number.isFinite(value)) return stop ? "Empty: the max loss applies." : "Empty: the max target applies.";
    const amount = money(Math.abs(value), values.currency);
    if (stop) return value < 0 ? `Closes at a loss of ${amount}.` : `Closes if the profit falls back to ${amount}.`;
    return value > 0 ? `Closes at a profit of ${amount}.` : `Closes if the loss recovers to ${amount}.`;
  }

  async function run(kind: "save" | "resume") {
    setErrors({});
    setMessage(null);
    const amounts = Object.fromEntries(AMOUNTS.map((name) => [name, parsed(values[name])])) as Record<Amount, number | null>;
    const body = { ...amounts, count_from: values.count_from, currency: values.currency };
    if (kind === "save") {
      const wrong: Record<string, string> = {};
      for (const name of LIMITS) {
        const value = amounts[name];
        if (value !== null && !(value > 0)) wrong[name] = "Enter an amount above 0, or leave it empty for no limit.";
      }
      for (const name of MOVED) {
        const value = amounts[name];
        if (value !== null && !Number.isFinite(value)) wrong[name] = "Enter a P&L, like -5000 or 5000, or leave it empty.";
      }
      if (Object.keys(wrong).length > 0) {
        setErrors(wrong);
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
      badge="BETA"
      description="When this account's strategy P&L reaches either amount, Volrix cancels its open entries, exits every strategy position at market, and lets no strategy enter here until the next day. Strategies keep running on their other accounts."
    >
      {limits.error && !data && <Notice tone="danger">{limits.error.message}</Notice>}
      {!data && !limits.error && <Skeleton lines={3} />}
      {data && (
        <>
          {data.hit && (
            <Notice
              tone="warning"
              title={data.closing ? `Hit its ${hitName(data.hit)}: closing positions` : `Stopped for the day by its ${hitName(data.hit)}`}
            >
              {data.hit.count_from === "entry" ? "P&L from entry" : "Today's P&L"} was {money(data.hit.pnl, data.hit.currency)} against a {hitName(data.hit)} of {money(data.hit.limit, data.hit.currency)}.{" "}
              {data.closing
                ? "Exits are going out. A position whose market is closed is exited when it opens, unless you resume before then."
                : data.not_closed.length > 0
                  ? "The account stays stopped until the position below is closed."
                  : "To trade here again today, change or remove the limit, then resume."}
            </Notice>
          )}
          {data.not_closed.length > 0 && (
            <Notice tone="danger" title={`Not closed: ${data.not_closed.join(", ")}`}>
              The exit failed, and Volrix sends it only once. The position is still open, and its stop-loss and target
              no longer watch it. Exit it from Positions, or close it at the broker and mark it flat there.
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
            P&amp;L counted now: <strong className="mono">{counted == null ? "—" : money(counted, data.currency)}</strong>
          </p>
          <div className="connect-grid">
            {LIMITS.map((name) => (
              <TextField
                key={name}
                id={`limit-${name}`}
                label={`${LABELS[name]} (${symbol})`}
                inputMode="decimal"
                placeholder="No limit"
                value={values[name]}
                onChange={(event) => setDraft({ ...values, [name]: event.target.value })}
                error={errors[name]}
              />
            ))}
          </div>
          <div className="field" role="group" aria-labelledby="limit-move-label">
            <span className="field-label" id="limit-move-label">Move them for today only</span>
            <p className="field-hint">
              Type the P&amp;L itself: 5000 protects that profit, -3000 stops at that loss. The limits above return the
              next day.
            </p>
            <div className="connect-grid">
              {MOVED.map((name) => (
                <TextField
                  key={name}
                  id={`limit-${name}`}
                  label={`${LABELS[name]} (${symbol})`}
                  placeholder="Not moved"
                  value={values[name]}
                  onChange={(event) => setDraft({ ...values, [name]: event.target.value })}
                  hint={movedHint(name)}
                  error={errors[name]}
                />
              ))}
            </div>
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
            pass the limit, because the exits fill at market. Each exit is sent once: if one fails, you get an alert and
            have to close that position yourself.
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
                disabled={busy !== null || data.not_closed.length > 0 || changed}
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
