"use client";

import { Fragment, useMemo, useState } from "react";

import type { PerformanceTrade } from "@/lib/api";
import { formatClockSeconds, formatIstFull } from "@/lib/format";
import { exact, money, toneFor, tradeDay } from "@/lib/performance";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { exitReasonLabel } from "./leg-format";
import { SortHeader } from "./sortable";
import { StatusPill, type Tone } from "./ui";

const PAGE = 100;

const RECON: Record<PerformanceTrade["recon_status"], { tone: Tone; label: string; hint: string }> = {
  matched: { tone: "success", label: "Matched", hint: "Fills agree with the engine and the broker's order book" },
  checked: { tone: "info", label: "Checked", hint: "Fills agree with the engine; the broker's book wasn't compared" },
  mismatch: { tone: "danger", label: "Mismatch", hint: "Something didn't agree. Open for details" },
  manual: { tone: "warning", label: "By hand", hint: "The exit was entered by hand under Unattended trades" },
};

const BROKER_STATE: Record<string, string> = {
  match: "Broker: matches",
  mismatch: "Broker: mismatch",
  unavailable: "Broker: not compared",
  pending: "Broker: waiting for the next build",
};

const COLUMNS: SortColumns<PerformanceTrade> = {
  exit: (trade) => Date.parse(trade.exit_at),
  strategy: (trade) => trade.strategy_name,
  account: (trade) => trade.account ?? String(trade.account_id),
  instrument: (trade) => trade.display ?? trade.instrument,
  side: (trade) => trade.side,
  qty: (trade) => trade.lots,
  entry: (trade) => Date.parse(trade.entry_at),
  exitPrice: (trade) => trade.exit_price,
  net: (trade) => trade.net_pnl,
  recon: (trade) => trade.recon_status,
};

function price(value: number | null | undefined, currency: string): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return value.toLocaleString(currency === "USD" ? "en-US" : "en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: currency === "USD" ? 6 : 2,
  });
}

function slippage(actual: number, reference: number | null, qty: number, buying: boolean): number | null {
  if (reference === null || reference === undefined) return null;
  return (buying ? actual - reference : reference - actual) * qty;
}

function fillTitle(
  label: string,
  at: string,
  actual: number,
  reference: number | null,
  cost: number | null,
  currency: string,
): string {
  const lines = [`${label} ${formatIstFull(at)}`, `Fill ${price(actual, currency)}`];
  if (reference !== null && reference !== undefined) {
    lines.push(`Signal ${price(reference, currency)}`);
    if (cost !== null) {
      const text = Math.abs(cost) < 1e-12 ? "none" : `${cost > 0 ? "cost" : "gain"} ${exact(Math.abs(cost), currency)}`;
      lines.push(`Slippage ${text}`);
    }
  }
  return lines.join("\n");
}

function lots(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(2);
}

function ReconDetail({ trade }: { trade: PerformanceTrade }) {
  const checks = trade.recon.checks ?? [];
  const broker = trade.recon.broker;
  return (
    <div className="pf-recon">
      <ul>
        {checks.map((check, index) => (
          <li key={`${check.kind}-${index}`} data-ok={check.ok}>
            <span aria-hidden="true">{check.ok ? "✓" : "✕"}</span>
            {check.text}
          </li>
        ))}
        {broker && (
          <li data-ok={broker.state === "match" ? true : broker.state === "mismatch" ? false : undefined}>
            <span aria-hidden="true">{broker.state === "match" ? "✓" : broker.state === "mismatch" ? "✕" : "·"}</span>
            <span>
              <strong>{BROKER_STATE[broker.state] ?? broker.state}</strong>
              {broker.text ? ` · ${broker.text}` : ""}
            </span>
          </li>
        )}
      </ul>
      {broker?.problems && broker.problems.length > 0 && (
        <ul className="pf-recon-problems">
          {broker.problems.map((problem) => (
            <li key={problem}>{problem}</li>
          ))}
        </ul>
      )}
      <p className="pf-faint">
        Leg <span className="mono">{trade.leg_uid}</span>
        {trade.leg_name ? ` · ${trade.leg_name}` : ""} · cycle {trade.cycle} · {trade.orders} orders
      </p>
    </div>
  );
}

export function TradesTable({ trades }: { trades: PerformanceTrade[] }) {
  const table = useSort("performance-trades", COLUMNS);
  const [open, setOpen] = useState<number | null>(null);
  const [shown, setShown] = useState(PAGE);
  const showStrategy = useMemo(() => new Set(trades.map((trade) => trade.strategy_id)).size > 1, [trades]);
  const showAccount = useMemo(() => new Set(trades.map((trade) => trade.account_id)).size > 1, [trades]);
  const rows = table.apply(trades);
  const visible = rows.slice(0, shown);
  const span = 8 + (showStrategy ? 1 : 0) + (showAccount ? 1 : 0);

  return (
    <>
      <div className="pf-table-scroll" tabIndex={0} role="region" aria-label="Trades">
        <table className="data-table data-table-hover pf-table pf-trades">
          <thead>
            <tr>
              <SortHeader table={table} column="exit">Exit date</SortHeader>
              {showStrategy && <SortHeader table={table} column="strategy">Strategy</SortHeader>}
              {showAccount && <SortHeader table={table} column="account">Account</SortHeader>}
              <SortHeader table={table} column="instrument">Instrument</SortHeader>
              <SortHeader table={table} column="side">Side</SortHeader>
              <SortHeader table={table} column="qty" className="num" end>Qty</SortHeader>
              <SortHeader table={table} column="entry" className="num" end>Entry</SortHeader>
              <SortHeader table={table} column="exitPrice" className="num" end>Exit</SortHeader>
              <SortHeader table={table} column="net" className="num" end>P&amp;L</SortHeader>
              <SortHeader table={table} column="recon">Recon</SortHeader>
            </tr>
          </thead>
          <tbody>
            {visible.map((trade) => {
              const c = trade.currency;
              const buying = trade.side === "buy";
              const entryCost = slippage(trade.entry_price, trade.entry_reference, trade.qty, buying);
              const exitCost = slippage(trade.exit_price, trade.exit_reference, trade.qty, !buying);
              const charges = trade.transaction_cost + trade.brokerage;
              const reason = exitReasonLabel(trade.exit_reason);
              const recon = RECON[trade.recon_status] ?? RECON.checked;
              const expanded = open === trade.id;
              return (
                <Fragment key={trade.id}>
                  <tr>
                    <td title={formatIstFull(trade.exit_at)}>
                      <span className="pf-cell-main">{tradeDay(trade.exit_date)}</span>
                    </td>
                    {showStrategy && (
                      <td className="pf-cell-name" title={trade.strategy_name}>
                        {trade.strategy_name}
                      </td>
                    )}
                    {showAccount && <td>{trade.account ?? `Account ${trade.account_id}`}</td>}
                    <td>
                      <span className="pf-cell-main">{trade.display ?? trade.instrument}</span>
                      {trade.leg_name && <span className="pf-cell-sub">{trade.leg_name}</span>}
                    </td>
                    <td>
                      <span className="pf-side" data-side={trade.side}>
                        {buying ? "Buy" : "Sell"}
                      </span>
                    </td>
                    <td className="num">
                      <span className="pf-cell-main">{lots(trade.lots)}</span>
                      <span className="pf-cell-sub">qty {trade.qty.toLocaleString("en-US", { maximumFractionDigits: 6 })}</span>
                    </td>
                    <td
                      className="num"
                      title={fillTitle("Entry", trade.entry_at, trade.entry_price, trade.entry_reference, entryCost, c)}
                    >
                      <span className="pf-cell-main">
                        {price(trade.entry_price, c)}
                        {entryCost !== null && Math.abs(entryCost) > 1e-12 && (
                          <i className="pf-slip" data-tone={entryCost > 0 ? "neg" : "pos"} aria-label="Slipped" />
                        )}
                      </span>
                      <span className="pf-cell-sub">
                        {trade.entry_date !== trade.exit_date ? `${tradeDay(trade.entry_date)} ` : ""}
                        {formatClockSeconds(trade.entry_at)}
                      </span>
                    </td>
                    <td
                      className="num"
                      title={`${fillTitle("Exit", trade.exit_at, trade.exit_price, trade.exit_reference, exitCost, c)}${
                        trade.exit_remark ? `\n${trade.exit_remark}` : ""
                      }`}
                    >
                      <span className="pf-cell-main">
                        {price(trade.exit_price, c)}
                        {exitCost !== null && Math.abs(exitCost) > 1e-12 && (
                          <i className="pf-slip" data-tone={exitCost > 0 ? "neg" : "pos"} aria-label="Slipped" />
                        )}
                      </span>
                      <span className="pf-cell-sub">
                        {formatClockSeconds(trade.exit_at)}
                        {reason ? ` · ${reason}` : ""}
                      </span>
                    </td>
                    <td
                      className="num"
                      title={`Net ${exact(trade.net_pnl, c)}\nGross ${exact(trade.gross_pnl, c)}\nTaxes and fees ${exact(trade.transaction_cost, c)}\nBrokerage ${exact(trade.brokerage, c)}`}
                    >
                      <span className="pf-amount pf-net pf-cell-main" data-tone={toneFor(trade.net_pnl)}>
                        {money(trade.net_pnl, c)}
                      </span>
                      <span className="pf-cell-sub">gross {money(trade.gross_pnl, c)}</span>
                      <span className="pf-cell-sub">chg {money(charges, c)}</span>
                    </td>
                    <td>
                      <button
                        type="button"
                        className="pf-recon-toggle"
                        aria-expanded={expanded}
                        title={recon.hint}
                        onClick={() => setOpen(expanded ? null : trade.id)}
                      >
                        <StatusPill tone={recon.tone}>{recon.label}</StatusPill>
                      </button>
                    </td>
                  </tr>
                  {expanded && (
                    <tr className="detail-row">
                      <td colSpan={span}>
                        <ReconDetail trade={trade} />
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
      {rows.length > shown && (
        <div className="pf-more-row">
          <span className="pf-faint">
            Showing {visible.length} of {rows.length} trades
          </span>
          <button type="button" className="pf-link" onClick={() => setShown((value) => value + PAGE)}>
            Show {Math.min(PAGE, rows.length - shown)} more
          </button>
        </div>
      )}
    </>
  );
}
