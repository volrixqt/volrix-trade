"use client";

import { useState } from "react";

import { ApiError, api, toApiError, type AccountLimits, type CountFrom, type LimitHit } from "@/lib/api";
import { formatMoney } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";

import { InfoTip, Segmented } from "./compact-ui";
import { SwapIcon } from "./icons";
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

const COUNTS: { value: CountFrom; label: string }[] = [
  { value: "today", label: "Today's move only" },
  { value: "entry", label: "From entry" },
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
  // Which P&L the user asked to see. Null shows the one the limits use.
  const [viewed, setViewed] = useState<CountFrom | null>(null);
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
  const view = viewed ?? values.count_from;
  const counted = view === "entry" ? data?.pnl_entry : data?.pnl_today;
  const money = (value: number, currency: string) => formatMoney(String(value), currency);
  const symbol = values.currency === "USD" ? "$" : "₹";

  function movedHint(name: (typeof MOVED)[number]) {
    const value = parsed(values[name]);
    const stop = name === "today_stop";
    if (value === null || !Number.isFinite(value)) return undefined;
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
      description={
        <>
          Reaching either one exits every strategy position here and blocks new entries until tomorrow.{" "}
          <InfoTip label="How the limits work">
            <ul>
              <li>Counts all strategies on this account, open and booked, before charges.</li>
              <li>Positional trades are closed too. Orders you place by hand aren&apos;t counted or closed.</li>
              <li>Exits fill at market, so the final P&amp;L can pass the limit.</li>
              <li>Each exit is sent once. If one fails, you get an alert and close that position yourself.</li>
              <li>Strategies keep running on their other accounts.</li>
            </ul>
          </InfoTip>
        </>
      }
      actions={
        data && (
          <button
            type="button"
            className="limit-pnl"
            title={view === "entry" ? "Show today's P&L" : "Show the P&L from entry"}
            onClick={() => setViewed(view === "entry" ? "today" : "entry")}
          >
            <span>
              {view === "entry" ? "P&L from entry" : "P&L today"}{" "}
              <strong className="mono">{counted == null ? "—" : money(counted, data.currency)}</strong>
              <SwapIcon size={13} />
            </span>
            {view !== values.count_from && <small>Not used by the limits</small>}
          </button>
        )
      }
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
          <div className="limit-count">
            <span className="field-label">
              Positions from earlier days
              <InfoTip label="About positions from earlier days">
                Today&apos;s move only counts from the previous day&apos;s close. From entry counts everything since you
                entered, so an old loss or profit can reach the limit today.
              </InfoTip>
            </span>
            <Segmented
              label="Positions from earlier days"
              value={values.count_from}
              options={COUNTS}
              onChange={(count_from) => {
                setViewed(null);
                setDraft({ ...values, count_from });
              }}
            />
          </div>
          <div className="limit-moved" role="group" aria-labelledby="limit-move-label">
            <span className="field-label">
              <span id="limit-move-label">Move for today only</span>
              <InfoTip label="About moving the limits for today">
                Replaces the max loss or target until tomorrow. Type the P&amp;L itself: 5000 protects that profit,
                -3000 stops at that loss.
              </InfoTip>
            </span>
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
