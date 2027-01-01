"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";

import { toApiError, type ExitResult, type LegList, type LegOut, type Money, type MoneyByCurrency } from "@/lib/api";
import { mergedMoney } from "@/lib/display-currency";
import { PNL_VIEW_NAMES, formatMoney, moneyEntries, shownMoney, tone, usePnlView } from "@/lib/monitor";
import { useApi } from "@/lib/use-api";

import { useDeltaView } from "./funds";
import { SwapIcon } from "./icons";

export function useNow(every = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), every);
    return () => window.clearInterval(timer);
  }, [every]);
  return now;
}

export function plural(count: number, one: string, many = `${one}s`): string {
  return `${count.toLocaleString("en-IN")} ${count === 1 ? one : many}`;
}

export function lotsText(lots: number): string {
  return plural(Number(lots.toFixed(6)), "lot");
}

export function multiplierText(multiplier: number): string {
  return `${multiplier.toLocaleString("en-IN")}× lots`;
}

export function multiplierTitle(multiplier: number): string {
  return `${plural(multiplier, "lot")} per strategy lot`;
}

export function Amount({
  value,
  currency,
  stale,
  className,
}: {
  value: number;
  currency: string;
  stale?: boolean;
  className?: string;
}) {
  return (
    <span className={["db-amount", className ?? ""].join(" ")} data-tone={tone(value)}>
      {formatMoney(value, currency)}
      {stale && <span className="db-stale" title="Some prices are stale" aria-label="stale" />}
    </span>
  );
}

/** Switches the dashboard and the top bar between today's P&L and the P&L from entry. */
export function PnlViewButton({ prefix = "" }: { prefix?: string }) {
  const [view, swap] = usePnlView();
  const other = view === "today" ? "the P&L from entry, which includes earlier days" : "today's P&L only";
  return (
    <button type="button" className="pnl-view db-muted" title={`Show ${other}`} onClick={swap}>
      {prefix}
      {PNL_VIEW_NAMES[view]}
      <SwapIcon size={12} />
    </button>
  );
}

export function MoneyList({
  money,
  empty = "—",
  detail,
}: {
  money: MoneyByCurrency;
  empty?: string;
  detail?: boolean;
}) {
  const view = useDeltaView();
  const entries = moneyEntries(mergedMoney(money, view));
  if (entries.length === 0) return <span className="db-muted">{empty}</span>;
  return (
    <span className="db-money-list">
      {entries.map(([currency, raw]) => {
        const item = shownMoney(raw, currency);
        return (
          <span key={currency} title={breakdown(item, currency)}>
            <Amount value={item.total} currency={currency} stale={item.stale} />
            {detail && <span className="db-money-detail">{breakdown(item, currency)}</span>}
          </span>
        );
      })}
    </span>
  );
}

export function breakdown(item: Money, currency: string): string {
  const shown = shownMoney(item, currency);
  return `Open ${formatMoney(shown.open, currency)} · Booked ${formatMoney(shown.booked, currency)}`;
}

export type Outcome = { text: string; failed?: boolean; lines?: string[] };

export type ExitReply = ExitResult & {
  results?: { uid: string; account_id: number; ok: boolean; symbol?: string | null; error?: string }[];
};

export function exitOutcome(result: ExitReply, what: string, labels: Map<number, string>): Outcome {
  if (result.requested === 0) return { text: `${what}: nothing was open, no order sent.` };
  const label = (id: number) => labels.get(id) ?? `Account ${id}`;
  const failed = result.failed.length;
  const sent = (result.results ?? [])
    .filter((item) => item.ok)
    .map((item) => `Sent: ${item.symbol || item.uid} on ${label(item.account_id)}`);
  const errors = result.failed.map((item) => {
    const symbol = result.results?.find((row) => row.uid === item.uid)?.symbol || item.uid;
    return `Failed: ${symbol} on ${label(item.account_id)}: ${item.error}`;
  });
  return {
    text: `${what}: ${result.sent} of ${plural(result.requested, "market exit order")} sent${
      failed ? `, ${failed} failed` : ""
    }.`,
    failed: failed > 0,
    lines: [...errors, ...sent],
  };
}

export function legExitOutcome(legs: LegOut[] | undefined, what: string, fallback: number): Outcome {
  const list = legs ?? [];
  const errors = list.flatMap((leg) =>
    leg.accounts
      .filter((account) => account.error && account.entered - account.exited > 0)
      .map((account) => `Failed: ${leg.display || leg.symbol} on ${account.label}: ${account.error}`),
  );
  const sent = list.map((leg) => `Sent: ${leg.display || leg.symbol}`);
  const count = list.length || fallback;
  return {
    text: `${what}: market exit sent for ${plural(count, "leg")}${errors.length ? `, ${errors.length} failed` : ""}.`,
    failed: errors.length > 0,
    lines: [...errors, ...sent],
  };
}

const quantity = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 6 });

const LEG_LIMIT = 2000;

type ExitRow = { key: string; strategy: string; instrument: string; side: string; lots: number; qty: number };

export function ExitPreview({
  strategyId,
  accountId,
  showStrategy = true,
}: {
  strategyId?: number;
  accountId?: number;
  showStrategy?: boolean;
}) {
  const path =
    strategyId === undefined
      ? `/legs?status=open&limit=${LEG_LIMIT}`
      : `/legs?status=open&strategy_id=${strategyId}&limit=${LEG_LIMIT}`;
  const { data, error } = useApi<LegList>(path);
  if (error) return <span className="db-muted">Couldn&apos;t load the open legs: {error.message}</span>;
  if (!data) return <span className="db-muted">Loading open legs…</span>;
  const groups = new Map<number, { label: string; paper: boolean; rows: ExitRow[] }>();
  for (const leg of data.legs) {
    if (leg.final) continue;
    for (const account of leg.accounts) {
      const held = account.entered - account.exited;
      if (held <= 0 || (accountId !== undefined && account.account_id !== accountId)) continue;
      const group = groups.get(account.account_id) ?? {
        label: account.label || `Account ${account.account_id}`,
        paper: account.broker === "paper",
        rows: [],
      };
      group.rows.push({
        key: `${leg.uid}-${account.account_id}`,
        strategy: leg.strategy_name,
        instrument: leg.display || leg.symbol,
        side: leg.side === "buy" ? "Long" : "Short",
        lots: held,
        qty: held * (leg.lot_size || 1),
      });
      groups.set(account.account_id, group);
    }
  }
  if (groups.size === 0) return <span className="db-muted">No open leg right now.</span>;
  const ordered = [...groups.entries()].sort(
    ([, a], [, b]) => Number(a.paper) - Number(b.paper) || a.label.localeCompare(b.label),
  );
  const rows = ordered.flatMap(([, group]) => group.rows);
  const lots = rows.reduce((total, row) => total + row.lots, 0);
  return (
    <div className="db-exit-wrap">
      <div className="db-exit-preview" tabIndex={0} aria-label="Legs to exit">
        {ordered.map(([id, group]) => (
          <div key={id} className="db-exit-group">
            <div className="db-exit-account">
              <strong>{group.label}</strong>
              <span data-tone={group.paper ? undefined : "danger"}>
                {group.paper ? "simulated fills" : "real market orders"}
              </span>
            </div>
            {group.rows.map((row) => (
              <div key={row.key} className="db-dialog-row">
                <span className="db-exit-leg">
                  <span>{row.instrument}</span>
                  {showStrategy && <span className="db-muted">{row.strategy}</span>}
                </span>
                <span className="db-muted">
                  {row.side} {lotsText(row.lots)} · qty {quantity.format(row.qty)}
                </span>
              </div>
            ))}
          </div>
        ))}
      </div>
      <p className="db-exit-total">
        <span>
          Total: {plural(rows.length, "exit order")} on {plural(ordered.length, "account")}
        </span>
        <span>{lotsText(lots)}</span>
      </p>
      {data.legs.length >= LEG_LIMIT && (
        <p className="db-dialog-error">
          More than {LEG_LIMIT.toLocaleString("en-IN")} open legs: this list may be incomplete. Check Positions.
        </p>
      )}
    </div>
  );
}

export type ConfirmSpec = {
  title: string;
  lines: ReactNode[];
  confirm: string | ((option: boolean) => string);
  danger?: boolean;
  option?: { label: string; initial: boolean; hint?: string };
  run: (option: boolean) => Promise<Outcome>;
};

export function ConfirmDialog({
  spec,
  onClose,
  onDone,
}: {
  spec: ConfirmSpec;
  onClose: () => void;
  onDone: (outcome: Outcome) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [option, setOption] = useState(spec.option?.initial ?? false);
  const cancel = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    cancel.current?.focus();
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape" && !busy) onClose();
    }
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [busy, onClose]);

  async function go() {
    setBusy(true);
    setError(null);
    try {
      onDone(await spec.run(option));
      onClose();
    } catch (reason) {
      setError(toApiError(reason, "That didn't go through. Try again.").message);
      setBusy(false);
    }
  }

  return (
    <div className="db-scrim" onMouseDown={(event) => event.target === event.currentTarget && !busy && onClose()}>
      <div
        className="db-dialog"
        data-danger={spec.danger || undefined}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="db-dialog-title"
      >
        <h2 id="db-dialog-title">{spec.title}</h2>
        <ul className="db-dialog-lines">
          {spec.lines.map((line, index) => (
            <li key={index}>{line}</li>
          ))}
        </ul>
        {spec.option && (
          <label className="db-dialog-option">
            <input type="checkbox" checked={option} onChange={(event) => setOption(event.target.checked)} />
            <span>
              {spec.option.label}
              {spec.option.hint && <small>{spec.option.hint}</small>}
            </span>
          </label>
        )}
        {error && (
          <p className="db-dialog-error" role="alert">
            {error}
          </p>
        )}
        <div className="db-dialog-actions">
          <button
            ref={cancel}
            type="button"
            className="button button-ghost button-sm"
            onClick={onClose}
            disabled={busy}
          >
            Cancel
          </button>
          <button
            type="button"
            className={`button button-sm ${spec.danger ? "button-danger" : "button-primary"}`}
            onClick={go}
            disabled={busy}
            aria-busy={busy || undefined}
          >
            {busy && <span className="spinner" aria-hidden="true" />}
            {typeof spec.confirm === "function" ? spec.confirm(option) : spec.confirm}
          </button>
        </div>
      </div>
    </div>
  );
}
