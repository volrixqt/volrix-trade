"use client";

import { useState } from "react";

import type { PerformanceContribution, PerformanceGroup, PerformanceReport } from "@/lib/api";
import { count, exact, isNumber, money, num, pct, toneFor } from "@/lib/performance";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { Segmented } from "./compact-ui";
import { SortHeader } from "./sortable";

const LABELS: Record<PerformanceGroup, string> = {
  account: "By account",
  strategy: "By strategy",
  pair: "By account × strategy",
};

const ORDER: PerformanceGroup[] = ["account", "strategy", "pair"];
const TOP = 10;

const COLUMNS: SortColumns<PerformanceContribution> = {
  name: (item) => `${item.account ?? ""} ${item.strategy ?? ""}`.trim().toLowerCase(),
  trades: (item) => item.trades,
  gross: (item) => item.gross ?? 0,
  charges: (item) => item.charges ?? 0,
  pnl: (item) => item.pnl ?? 0,
  share: (item) => item.share ?? 0,
  winRate: (item) => item.winRate ?? 0,
  profitFactor: (item) => item.profitFactor ?? Number.POSITIVE_INFINITY,
  maxDrawdown: (item) => item.maxDrawdown ?? 0,
};

export type ContributionPick = { accountId?: number | null; strategyId?: number | null };

function Name({ item, group }: { item: PerformanceContribution; group: PerformanceGroup }) {
  if (group === "account") return <span className="pf-cell-main">{item.account ?? `Account ${item.account_id}`}</span>;
  if (group === "strategy") return <span className="pf-cell-main">{item.strategy ?? `Strategy ${item.strategy_id}`}</span>;
  return (
    <>
      <span className="pf-cell-main">{item.strategy ?? `Strategy ${item.strategy_id}`}</span>
      <span className="pf-cell-sub">{item.account ?? `Account ${item.account_id}`}</span>
    </>
  );
}

export function ContributionCard({
  report,
  onPick,
}: {
  report: PerformanceReport;
  onPick?: (pick: ContributionPick) => void;
}) {
  const groups = ORDER.filter((group) => (report.contributions?.[group]?.length ?? 0) > 0);
  const [chosen, setChosen] = useState<PerformanceGroup | null>(null);
  const [expanded, setExpanded] = useState(false);
  const table = useSort("performance-contribution", COLUMNS);
  if (groups.length === 0) return null;
  const group = chosen && groups.includes(chosen) ? chosen : groups[0];
  const items = report.contributions[group] ?? [];
  const c = report.currency;
  const widest = Math.max(...items.map((item) => Math.abs(item.pnl ?? 0)), 0);
  const sorted = table.apply(items);
  const rows = expanded ? sorted : sorted.slice(0, TOP);
  const pick = (item: PerformanceContribution) => {
    if (!onPick) return;
    onPick({
      accountId: group === "strategy" ? undefined : item.account_id,
      strategyId: group === "account" ? undefined : item.strategy_id,
    });
  };

  return (
    <section className="pf-card pf-contribution" aria-labelledby="pf-contribution-title">
      <div className="pf-card-head">
        <h2 id="pf-contribution-title">Contribution</h2>
        <span className="pf-faint">
          {report.basis === "net" ? "Net of charges" : "Gross"} · share of the total P&amp;L
          {onPick ? " · select a row to open it" : ""}
        </span>
        {groups.length > 1 && (
          <span className="pf-contribution-tabs">
            <Segmented
              label="Group by"
              value={group}
              options={groups.map((item) => ({ value: item, label: LABELS[item] }))}
              onChange={setChosen}
            />
          </span>
        )}
      </div>
      <div className="pf-table-scroll" tabIndex={0} role="region" aria-label={`Contribution ${LABELS[group].toLowerCase()}`}>
        <table className="data-table pf-table pf-contribution-table" data-pick={onPick ? true : undefined}>
          <thead>
            <tr>
              <SortHeader table={table} column="name">
                {group === "account" ? "Account" : group === "strategy" ? "Strategy" : "Strategy · account"}
              </SortHeader>
              <SortHeader table={table} column="pnl" className="num" end>P&amp;L</SortHeader>
              <SortHeader table={table} column="share" className="num" end>Share</SortHeader>
              <SortHeader table={table} column="trades" className="num" end>Trades</SortHeader>
              <SortHeader table={table} column="winRate" className="num" end>Win rate</SortHeader>
              <SortHeader table={table} column="profitFactor" className="num" end>PF</SortHeader>
              <SortHeader table={table} column="maxDrawdown" className="num" end>Max DD</SortHeader>
              <SortHeader table={table} column="gross" className="num" end>Gross</SortHeader>
              <SortHeader table={table} column="charges" className="num" end>Charges</SortHeader>
            </tr>
          </thead>
          <tbody>
            {rows.map((item) => {
              const width = widest > 0 && isNumber(item.pnl) ? (Math.abs(item.pnl) / widest) * 100 : 0;
              return (
                <tr
                  key={item.key}
                  onClick={onPick ? () => pick(item) : undefined}
                  onKeyDown={
                    onPick
                      ? (event) => {
                          if (event.key === "Enter" || event.key === " ") {
                            event.preventDefault();
                            pick(item);
                          }
                        }
                      : undefined
                  }
                  tabIndex={onPick ? 0 : undefined}
                >
                  <td className="pf-contribution-name">
                    <Name item={item} group={group} />
                  </td>
                  <td className="num pf-contribution-pnl">
                    <span className="pf-amount" data-tone={toneFor(item.pnl)} title={exact(item.pnl, c)}>
                      {money(item.pnl, c)}
                    </span>
                    <span className="pf-contribution-bar" aria-hidden="true">
                      <i data-tone={toneFor(item.pnl)} style={{ width: `${width}%` }} />
                    </span>
                  </td>
                  <td className="num" data-tone={toneFor(item.share)}>
                    {isNumber(item.share) ? pct(item.share) : "—"}
                  </td>
                  <td className="num">{count(item.trades)}</td>
                  <td className="num">{isNumber(item.winRate) ? pct(item.winRate) : "—"}</td>
                  <td className="num">
                    {isNumber(item.profitFactor) ? num(item.profitFactor) : (item.winRate ?? 0) > 0 ? "∞" : "—"}
                  </td>
                  <td className="num">
                    <span className="pf-amount" data-tone={toneFor(item.maxDrawdown)} title={exact(item.maxDrawdown, c)}>
                      {money(item.maxDrawdown, c)}
                    </span>
                  </td>
                  <td className="num">
                    <span className="pf-amount" data-tone={toneFor(item.gross)}>{money(item.gross, c)}</span>
                  </td>
                  <td className="num">{money(item.charges, c)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {items.length > TOP && (
        <div className="pf-more-row">
          <span className="pf-faint">
            Showing {rows.length} of {items.length}
          </span>
          <button type="button" className="pf-link" onClick={() => setExpanded((value) => !value)}>
            {expanded ? `Show top ${TOP}` : `Show ${items.length - TOP} more`}
          </button>
        </div>
      )}
    </section>
  );
}
