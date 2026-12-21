"use client";

import { useId, useMemo, useState, type PointerEvent, type ReactNode } from "react";

import type { PerformanceReport } from "@/lib/api";
import {
  MONTHS,
  compactMoney,
  day,
  exact,
  isNumber,
  money,
  monthLabel,
  pct,
  scale,
  shortDay,
  toneFor,
} from "@/lib/performance";

import { axisMoney, useWidth } from "./mtm-chart";

const LEFT = 62;
const RIGHT = 12;

function safeId(value: string): string {
  return value.replace(/[^a-zA-Z0-9_-]/g, "");
}

function slots(width: number, count: number) {
  const plot = Math.max(1, width - LEFT - RIGHT);
  const slot = plot / Math.max(1, count);
  return { plot, slot, x: (index: number) => LEFT + slot * (index + 0.5) };
}

function dateTicks(dates: string[], plot: number): { index: number; label: string }[] {
  if (dates.length === 0) return [];
  const most = Math.max(2, Math.floor(plot / 84));
  const stride = Math.max(1, Math.ceil(dates.length / most));
  const first = dates[0];
  const last = dates[dates.length - 1];
  const long = Date.parse(last) - Date.parse(first) > 300 * 86_400_000;
  const ticks: { index: number; label: string }[] = [];
  for (let index = 0; index < dates.length; index += stride) {
    ticks.push({ index, label: long ? monthLabel(dates[index]) : shortDay(dates[index]) });
  }
  return ticks;
}

function useHover(count: number, slot: number) {
  const [index, setIndex] = useState<number | null>(null);
  function move(event: PointerEvent<SVGSVGElement>) {
    if (count === 0) return;
    const box = event.currentTarget.getBoundingClientRect();
    const next = Math.floor((event.clientX - box.left - LEFT) / slot);
    setIndex(Math.min(count - 1, Math.max(0, next)));
  }
  return { index, move, leave: () => setIndex(null) };
}

function Tooltip({ x, width, top, children }: { x: number; width: number; top: number; children: ReactNode }) {
  const flip = x > width / 2;
  return (
    <div
      className="pf-tip"
      role="presentation"
      style={{ top, left: flip ? undefined : x + 12, right: flip ? width - x + 12 : undefined }}
    >
      {children}
    </div>
  );
}

function YAxis({
  ticks,
  y,
  width,
  currency,
}: {
  ticks: number[];
  y: (value: number) => number;
  width: number;
  currency: string;
}) {
  return (
    <g className="pf-axis">
      {ticks.map((tick) => (
        <g key={tick}>
          <line x1={LEFT} x2={width - RIGHT} y1={y(tick)} y2={y(tick)} className={tick === 0 ? "pf-zero" : "pf-grid"} />
          <text x={LEFT - 8} y={y(tick)} dy="0.32em" textAnchor="end">
            {axisMoney(tick, currency)}
          </text>
        </g>
      ))}
    </g>
  );
}

export function EquityChart({ report }: { report: PerformanceReport }) {
  const [ref, width] = useWidth();
  const gradient = safeId(useId());
  const currency = report.currency;
  const days = report.daywisePnl;
  const drawdowns = useMemo(() => {
    const byDate = new Map(report.drawdown.series.map((row) => [row.date, row.drawdown]));
    return days.map((row) => byDate.get(row.date) ?? 0);
  }, [days, report.drawdown.series]);
  const [showBands, setShowBands] = useState(true);
  const top = 236;
  const gap = 30;
  const bottom = 104;
  const axis = 22;
  const height = top + gap + bottom + axis;
  const { plot, slot, x } = slots(width, days.length);
  const hover = useHover(days.length, slot);

  if (days.length === 0) return <p className="pf-chart-empty">No trading days in this range.</p>;

  const equity = scale(
    days.map((row) => row.cumulativePnl),
    5,
  );
  const ey = (value: number) => 10 + ((equity.hi - value) / (equity.hi - equity.lo)) * (top - 20);
  const dd = scale(drawdowns, 2);
  const ddTop = top + gap;
  const dy = (value: number) => ddTop + ((dd.hi - value) / (dd.hi - dd.lo)) * (bottom - 8);
  const line = days.map((row, index) => `${index ? "L" : "M"}${x(index).toFixed(1)},${ey(row.cumulativePnl).toFixed(1)}`).join("");
  const first = x(0);
  const last = x(days.length - 1);
  const area = `${line}L${last.toFixed(1)},${ey(0).toFixed(1)}L${first.toFixed(1)},${ey(0).toFixed(1)}Z`;
  const ddLine = drawdowns.map((value, index) => `${index ? "L" : "M"}${x(index).toFixed(1)},${dy(value).toFixed(1)}`).join("");
  const ddArea = `${ddLine}L${last.toFixed(1)},${dy(0).toFixed(1)}L${first.toFixed(1)},${dy(0).toFixed(1)}Z`;
  const dates = days.map((row) => row.date);
  const index = hover.index;
  const point = index !== null ? days[index] : null;
  const indexOf = new Map(dates.map((date, position) => [date, position]));
  const bands = showBands
    ? report.drawdown.drawdownPeriods
        .map((period) => {
          const start = indexOf.get(period.startDate);
          const end = indexOf.get(period.endDate);
          return start === undefined || end === undefined ? null : { start, end, key: `${period.startDate}-${period.endDate}` };
        })
        .filter((band): band is { start: number; end: number; key: string } => band !== null)
    : [];

  return (
    <div className="pf-chart" ref={ref}>
      <div className="pf-chart-legend">
        <span>
          <i className="pf-key" data-kind="equity" />
          Cumulative P&amp;L
        </span>
        {report.drawdown.drawdownPeriods.length > 0 && (
          <label className="pf-check">
            <input type="checkbox" checked={showBands} onChange={(event) => setShowBands(event.target.checked)} />
            Highlight drawdowns
          </label>
        )}
      </div>
      {width > 0 && (
        <svg
          className="pf-svg"
          width={width}
          height={height}
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label={`Cumulative P&L over ${days.length} trading days, with the drawdown below`}
          onPointerMove={hover.move}
          onPointerLeave={hover.leave}
        >
          <defs>
            <linearGradient id={gradient} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" className="pf-stop-strong" />
              <stop offset="100%" className="pf-stop-soft" />
            </linearGradient>
          </defs>
          {bands.map((band) => (
            <rect
              key={band.key}
              className="pf-band"
              x={x(band.start) - slot / 2}
              width={(band.end - band.start + 1) * slot}
              y={0}
              height={top}
            />
          ))}
          <YAxis ticks={equity.ticks} y={ey} width={width} currency={currency} />
          <path d={area} fill={`url(#${gradient})`} />
          <path d={line} className="pf-line" />
          {days.length === 1 && <circle cx={x(0)} cy={ey(days[0].cumulativePnl)} r={3.5} className="pf-dot" />}
          <text x={LEFT} y={ddTop - 10} className="pf-panel-label">
            <tspan className="pf-key-text">■</tspan> Drawdown
          </text>
          <YAxis ticks={dd.ticks} y={dy} width={width} currency={currency} />
          <path d={ddArea} className="pf-dd-area" />
          <path d={ddLine} className="pf-dd-line" />
          {days.length === 1 && <circle cx={x(0)} cy={dy(drawdowns[0])} r={3} className="pf-dd-dot" />}
          <g className="pf-axis">
            {dateTicks(dates, plot).map((tick) => (
              <text key={tick.index} x={x(tick.index)} y={height - 6} textAnchor="middle">
                {tick.label}
              </text>
            ))}
          </g>
          {index !== null && point && (
            <g className="pf-cursor">
              <line x1={x(index)} x2={x(index)} y1={0} y2={ddTop + bottom} />
              <circle cx={x(index)} cy={ey(point.cumulativePnl)} r={3.5} className="pf-dot" />
              <circle cx={x(index)} cy={dy(drawdowns[index])} r={3} className="pf-dd-dot" />
            </g>
          )}
        </svg>
      )}
      {index !== null && point && (
        <Tooltip x={x(index)} width={width} top={24}>
          <strong>{day(point.date)}</strong>
          <span>
            Cumulative <b data-tone={toneFor(point.cumulativePnl)}>{money(point.cumulativePnl, currency)}</b>
          </span>
          <span>
            Day <b data-tone={toneFor(point.pnl)}>{money(point.pnl, currency)}</b>
          </span>
          <span>
            Drawdown <b data-tone={toneFor(drawdowns[index])}>{money(drawdowns[index], currency)}</b>
          </span>
        </Tooltip>
      )}
    </div>
  );
}

export function DailyBars({ report }: { report: PerformanceReport }) {
  const [ref, width] = useWidth();
  const currency = report.currency;
  const days = report.daywisePnl;
  const height = 190;
  const axis = 22;
  const plotHeight = height - axis - 10;
  const { plot, slot, x } = slots(width, days.length);
  const hover = useHover(days.length, slot);

  if (days.length === 0) return <p className="pf-chart-empty">No trading days in this range.</p>;

  const bounds = scale(
    days.map((row) => row.pnl),
    4,
  );
  const y = (value: number) => 8 + ((bounds.hi - value) / (bounds.hi - bounds.lo)) * plotHeight;
  const bar = Math.max(1, Math.min(28, slot * 0.72));
  const index = hover.index;
  const point = index !== null ? days[index] : null;

  return (
    <div className="pf-chart" ref={ref}>
      {width > 0 && (
        <svg
          className="pf-svg"
          width={width}
          height={height}
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label={`Daily P&L for ${days.length} trading days`}
          onPointerMove={hover.move}
          onPointerLeave={hover.leave}
        >
          <YAxis ticks={bounds.ticks} y={y} width={width} currency={currency} />
          {days.map((row, position) => {
            const top = Math.min(y(row.pnl), y(0));
            return (
              <rect
                key={row.date}
                className="pf-bar"
                data-tone={toneFor(row.pnl)}
                data-active={position === index || undefined}
                x={x(position) - bar / 2}
                width={bar}
                y={top}
                height={Math.max(1, Math.abs(y(row.pnl) - y(0)))}
                rx={bar > 6 ? 2 : 0}
              />
            );
          })}
          <g className="pf-axis">
            {dateTicks(
              days.map((row) => row.date),
              plot,
            ).map((tick) => (
              <text key={tick.index} x={x(tick.index)} y={height - 6} textAnchor="middle">
                {tick.label}
              </text>
            ))}
          </g>
        </svg>
      )}
      {index !== null && point && (
        <Tooltip x={x(index)} width={width} top={8}>
          <strong>{day(point.date)}</strong>
          <span>
            P&amp;L <b data-tone={toneFor(point.pnl)}>{money(point.pnl, currency)}</b>
          </span>
        </Tooltip>
      )}
    </div>
  );
}

function heat(value: number, max: number): string {
  const share = Math.round(12 + 48 * Math.min(1, Math.abs(value) / max));
  return `color-mix(in srgb, var(--${value < 0 ? "danger" : "success"}) ${share}%, var(--surface))`;
}

export function MonthlyHeatmap({ report }: { report: PerformanceReport }) {
  const currency = report.currency;
  const capital = isNumber(report.capital) && report.capital > 0 ? report.capital : null;
  const cells = new Map(report.monthly.map((row) => [`${row.year}-${row.month}`, row]));
  const years = [...new Set(report.monthly.map((row) => row.year))].sort((a, b) => b - a);
  const yearly = new Map(report.yearly.map((row) => [row.year, row]));
  const max = Math.max(...report.monthly.map((row) => Math.abs(row.pnl)), 0) || 1;
  if (years.length === 0) return null;
  return (
    <div className="pf-heat-scroll" tabIndex={0} role="region" aria-label="Monthly returns">
      <table className="pf-heat">
        <thead>
          <tr>
            <th scope="col">Year</th>
            {MONTHS.map((name) => (
              <th scope="col" key={name}>
                {name}
              </th>
            ))}
            <th scope="col" className="pf-heat-total">
              Year total
            </th>
          </tr>
        </thead>
        <tbody>
          {years.map((year) => {
            const total = yearly.get(year);
            return (
              <tr key={year}>
                <th scope="row">{year}</th>
                {MONTHS.map((name, month) => {
                  const cell = cells.get(`${year}-${month + 1}`);
                  if (!cell) return <td key={name} className="pf-heat-empty" />;
                  return (
                    <td
                      key={name}
                      style={{ background: cell.pnl === 0 ? undefined : heat(cell.pnl, max) }}
                      title={`${name} ${year}: ${exact(cell.pnl, currency)} over ${cell.days} trading ${cell.days === 1 ? "day" : "days"}`}
                    >
                      <span className="pf-heat-value">{compactMoney(cell.pnl, currency)}</span>
                      {capital && <span className="pf-heat-pct">({pct(cell.returnPct)})</span>}
                    </td>
                  );
                })}
                <td className="pf-heat-total" data-tone={toneFor(total?.pnl)}>
                  <span className="pf-heat-value" title={total ? exact(total.pnl, currency) : undefined}>
                    {compactMoney(total?.pnl, currency)}
                  </span>
                  {capital && total && (
                    <span className="pf-heat-pct">
                      {pct(total.returnPct)} · <span data-tone="neg">DD {pct(total.maxDrawdownPct)}</span>
                    </span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
