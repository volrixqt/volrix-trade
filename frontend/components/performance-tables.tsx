"use client";

import { useState } from "react";

import type { PerformanceDrawdownPeriod, PerformanceReport } from "@/lib/api";
import { count, day, exact, money, pct, toneFor } from "@/lib/performance";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { SortHeader } from "./sortable";

function Amount({ value, currency }: { value: number | null | undefined; currency: string }) {
  return (
    <span className="pf-amount" data-tone={toneFor(value)} title={value === null || value === undefined ? undefined : exact(value, currency)}>
      {money(value, currency)}
    </span>
  );
}

export function YearlyTable({ report }: { report: PerformanceReport }) {
  const capital = report.capital !== null && report.capital > 0;
  return (
    <div className="pf-table-scroll" tabIndex={0} role="region" aria-label="Yearly breakdown">
      <table className="data-table pf-table">
        <thead>
          <tr>
            <th scope="col">Year</th>
            <th scope="col" className="num">P&amp;L</th>
            {capital && <th scope="col" className="num">Return</th>}
            <th scope="col" className="num">Max DD</th>
            {capital && <th scope="col" className="num">Max DD %</th>}
            <th scope="col" className="num">Win days</th>
            <th scope="col" className="num">Loss days</th>
            <th scope="col" className="num">Win rate</th>
          </tr>
        </thead>
        <tbody>
          {[...report.yearly].reverse().map((row) => (
            <tr key={row.year}>
              <td>{row.year}</td>
              <td className="num">
                <Amount value={row.pnl} currency={report.currency} />
              </td>
              {capital && (
                <td className="num" data-tone={toneFor(row.returnPct)}>
                  {pct(row.returnPct)}
                </td>
              )}
              <td className="num">
                <Amount value={row.maxDrawdown} currency={report.currency} />
              </td>
              {capital && <td className="num">{pct(row.maxDrawdownPct)}</td>}
              <td className="num">{count(row.winDays)}</td>
              <td className="num">{count(row.lossDays)}</td>
              <td className="num">{pct(row.winRate)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function WeekdayTable({ report }: { report: PerformanceReport }) {
  return (
    <div className="pf-table-scroll" tabIndex={0} role="region" aria-label="P&L by weekday">
      <table className="data-table pf-table">
        <thead>
          <tr>
            <th scope="col">Day</th>
            <th scope="col" className="num">P&amp;L</th>
            <th scope="col" className="num">Days</th>
            <th scope="col" className="num">Won</th>
            <th scope="col" className="num">Avg / day</th>
          </tr>
        </thead>
        <tbody>
          {report.weekday.map((row) => (
            <tr key={row.weekday}>
              <td>{row.weekday}</td>
              <td className="num">
                <Amount value={row.pnl} currency={report.currency} />
              </td>
              <td className="num">{count(row.days)}</td>
              <td className="num">{count(row.winDays)}</td>
              <td className="num">
                <Amount value={row.avg} currency={report.currency} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const PERIOD_COLUMNS: SortColumns<PerformanceDrawdownPeriod> = {
  maxDrawdown: (row) => row.maxDrawdown,
  start: (row) => row.startDate,
  trough: (row) => row.maxDrawdownDate,
  end: (row) => row.endDate,
  tradingDays: (row) => row.tradingDays,
  toTrough: (row) => row.timeForMaxDrawdown,
  toRecover: (row) => (row.recovered ? row.timeForRecovery : null),
};

export function DrawdownPeriodsTable({ report }: { report: PerformanceReport }) {
  const table = useSort("performance-drawdowns", PERIOD_COLUMNS);
  const [expanded, setExpanded] = useState(false);
  const periods = report.drawdown.drawdownPeriods;
  if (periods.length === 0) return <p className="pf-quiet">No drawdown periods: a clean run.</p>;
  const deepest = Math.min(...periods.map((period) => period.maxDrawdown));
  const sorted = table.apply(periods);
  const visible = expanded ? sorted : sorted.slice(0, 10);
  return (
    <>
      <div className="pf-table-scroll" tabIndex={0} role="region" aria-label="Drawdown periods">
        <table className="data-table pf-table">
          <thead>
            <tr>
              <SortHeader table={table} column="maxDrawdown">Max drawdown</SortHeader>
              <SortHeader table={table} column="start" className="num" end>Start</SortHeader>
              <SortHeader table={table} column="trough" className="num" end>Trough</SortHeader>
              <SortHeader table={table} column="end" className="num" end>End</SortHeader>
              <SortHeader table={table} column="tradingDays" className="num" end>Trading days</SortHeader>
              <SortHeader table={table} column="toTrough" className="num" end>Days to trough</SortHeader>
              <SortHeader table={table} column="toRecover" className="num" end>Days to recover</SortHeader>
            </tr>
          </thead>
          <tbody>
            {visible.map((period) => {
              const worst = period.maxDrawdown === deepest;
              return (
                <tr key={`${period.startDate}-${period.endDate}`} data-worst={worst || undefined}>
                  <td>
                    <span className="pf-amount" data-tone="neg" title={exact(period.maxDrawdown, report.currency)}>
                      {money(period.maxDrawdown, report.currency)}
                    </span>
                    {worst && <span className="pf-worst">Worst</span>}
                  </td>
                  <td className="num">{day(period.startDate)}</td>
                  <td className="num">{day(period.maxDrawdownDate)}</td>
                  <td className="num">{period.recovered ? day(period.endDate) : "—"}</td>
                  <td className="num">{count(period.tradingDays)}</td>
                  <td className="num">{count(period.timeForMaxDrawdown)}</td>
                  <td className="num">
                    {period.recovered ? count(period.timeForRecovery) : <span className="pf-open">Not recovered</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {periods.length > 10 && (
        <div className="pf-more-row">
          <span className="pf-faint">
            Showing {visible.length} of {periods.length} periods
          </span>
          <button type="button" className="pf-link" onClick={() => setExpanded((value) => !value)}>
            {expanded ? "Show top 10" : `Show ${periods.length - 10} more`}
          </button>
        </div>
      )}
    </>
  );
}

export function CalendarTables({ report }: { report: PerformanceReport }) {
  return (
    <div className="pf-pair">
      <section className="pf-card">
        <div className="pf-card-head">
          <h2>Yearly breakdown</h2>
        </div>
        <YearlyTable report={report} />
      </section>
      <section className="pf-card">
        <div className="pf-card-head">
          <h2>By weekday</h2>
        </div>
        <WeekdayTable report={report} />
      </section>
    </div>
  );
}
