"use client";

import type { ReactNode } from "react";

import type { PerformanceChargeKey, PerformanceReport } from "@/lib/api";
import { count, day, exact, isNumber, money, num, pct, plural, toneFor, type Tone } from "@/lib/performance";

import { BrokerageButton } from "./performance-brokerage";
import { Button } from "./ui";

function Tile({
  label,
  value,
  title,
  sub,
  tone = "neutral",
}: {
  label: string;
  value: string;
  title?: string;
  sub?: ReactNode;
  tone?: Tone;
}) {
  return (
    <div className="pf-tile">
      <p className="pf-tile-label">{label}</p>
      <p className="pf-tile-value" data-tone={value === "—" ? "neutral" : tone} title={title}>
        {value}
      </p>
      {sub ? <p className="pf-tile-sub">{sub}</p> : null}
    </div>
  );
}

function shifted(value: number | null | undefined, by: number): number | null {
  return isNumber(value) ? value - by : null;
}

export function HeadlineMetrics({ report }: { report: PerformanceReport }) {
  const m = report.metrics;
  const c = report.currency;
  const capital = isNumber(report.capital) && report.capital > 0 ? report.capital : null;
  const cash = (value: number | null | undefined) => money(value, c);
  const full = (value: number | null | undefined) => (isNumber(value) ? `Exact: ${exact(value, c)}` : undefined);
  const wins = report.tradewisePnl.filter((trade) => trade.pnl > 0).length;
  const losses = report.tradewisePnl.filter((trade) => trade.pnl < 0).length;
  const trades = m.totalTrades ?? report.trades;
  const months = report.monthly.length;
  const days = report.days;
  const maxDd = isNumber(m.maxDrawdown) ? -Math.abs(m.maxDrawdown) : null;
  const profitFactor = isNumber(m.profitFactor) ? m.profitFactor : wins > 0 && losses === 0 ? Infinity : null;
  const avgMonthlyPct = capital && isNumber(m.avgMonthly) ? (m.avgMonthly / capital) * 100 : null;
  const streakPct = (value: number | null | undefined) =>
    capital && isNumber(value) ? ` · ${pct((Math.abs(value) / capital) * 100)} cap` : "";

  return (
    <section className="pf-tiles" aria-label="Headline metrics">
      <Tile
        label="Total returns"
        value={cash(m.totalReturns)}
        title={full(m.totalReturns)}
        tone={toneFor(m.totalReturns)}
        sub={
          <>
            {capital ? `${pct(m.returnOnCapitalPct)} · ` : ""}
            <span className="pf-faint">{plural(trades, "trade")}</span>
          </>
        }
      />
      <Tile label="CAGR" value={pct(m.cagrPct)} tone={toneFor(m.cagrPct)} />
      <Tile
        label="Annual return"
        value={pct(m.annualReturnOnCapitalPct)}
        tone={toneFor(m.annualReturnOnCapitalPct)}
        sub={isNumber(m.annualVolatilityPct) ? `vol ${pct(m.annualVolatilityPct)}` : undefined}
      />
      <Tile
        label="Max drawdown"
        value={cash(maxDd)}
        title={full(maxDd)}
        tone={maxDd ? "neg" : "neutral"}
        sub={
          isNumber(m.maxDrawdownPct)
            ? `${pct(m.maxDrawdownPct)} of capital`
            : m.maxdrawdown_Date
              ? day(m.maxdrawdown_Date)
              : undefined
        }
      />
      <Tile label="Win rate (trades)" value={pct(m["winRate(trades)"])} sub={`${wins}W / ${losses}L`} />
      <Tile
        label="Profit factor"
        value={profitFactor === Infinity ? "∞" : num(profitFactor)}
        tone={toneFor(profitFactor === Infinity ? 1 : shifted(profitFactor, 1))}
      />
      <Tile label="Sharpe" value={num(m.sharpeRatio)} tone={toneFor(m.sharpeRatio)} />
      <Tile label="Calmar" value={num(m.calmarRatio)} tone={toneFor(m.calmarRatio)} />
      <Tile
        label="Avg win"
        value={cash(m["avgProfit/trade"])}
        title={full(m["avgProfit/trade"])}
        tone={toneFor(m["avgProfit/trade"])}
        sub={`avg loss ${cash(m["avgLoss/trade"])}`}
      />
      <Tile label="Return / MaxDD" value={num(m.returntoMaxDD)} tone={toneFor(m.returntoMaxDD)} sub="RMDD" />
      <Tile
        label="Win rate (daily)"
        value={pct(m["winRate(daily)"])}
        tone={toneFor(shifted(m["winRate(daily)"], 50))}
      />
      <Tile
        label="Avg monthly"
        value={cash(m.avgMonthly)}
        title={full(m.avgMonthly)}
        tone={toneFor(m.avgMonthly)}
        sub={avgMonthlyPct !== null ? pct(avgMonthlyPct) : undefined}
      />
      <Tile label="Expectancy" value={num(m.expectancy)} tone={toneFor(m.expectancy)} />
      <div className="pf-tile">
        <p className="pf-tile-label">Max consecutive</p>
        <div className="pf-streaks">
          <span className="pf-streak" data-tone="pos">
            {count(m.consecutiveWinsNo ?? 0)} {(m.consecutiveWinsNo ?? 0) === 1 ? "win" : "wins"}
          </span>
          <span className="pf-tile-sub" title={full(m.consecutiveWinsPnl)}>
            {cash(m.consecutiveWinsPnl ?? 0)}
            {streakPct(m.consecutiveWinsPnl)}
          </span>
          <span className="pf-streak" data-tone="neg">
            {count(m.consecutiveLossNo ?? 0)} {(m.consecutiveLossNo ?? 0) === 1 ? "loss" : "losses"}
          </span>
          <span className="pf-tile-sub" title={full(m.consecutiveLossPnl)}>
            {cash(isNumber(m.consecutiveLossPnl) ? Math.abs(m.consecutiveLossPnl) : 0)}
            {streakPct(m.consecutiveLossPnl)}
          </span>
        </div>
      </div>
      <Tile
        label="Risk : Reward"
        value={isNumber(m.rrRatio) ? `1 : ${num(m.rrRatio)}` : "—"}
        tone={toneFor(shifted(m.rrRatio, 1))}
        sub="Average loss : average win"
      />
      <Tile
        label="Avg trades / day"
        value={num(m.avgTradesPerDay, 1)}
        sub={months ? `${num(trades / months, 1)} per active month` : undefined}
      />
      <Tile
        label="Avg profitable day"
        value={cash(days.avgProfitableDay)}
        title={full(days.avgProfitableDay)}
        tone={toneFor(days.avgProfitableDay)}
        sub={plural(days.profitableDays ?? 0, "profitable day")}
      />
      <Tile
        label="Avg losing day"
        value={cash(days.avgLosingDay)}
        title={full(days.avgLosingDay)}
        tone={toneFor(days.avgLosingDay)}
        sub={plural(days.losingDays ?? 0, "losing day")}
      />
      <Tile
        label="Best day"
        value={cash(days.bestDay?.pnl)}
        title={full(days.bestDay?.pnl)}
        tone={toneFor(days.bestDay?.pnl)}
        sub={days.bestDay ? day(days.bestDay.date) : "No trading days"}
      />
      <Tile
        label="Worst day"
        value={cash(days.worstDay?.pnl)}
        title={full(days.worstDay?.pnl)}
        tone={toneFor(days.worstDay?.pnl)}
        sub={days.worstDay ? day(days.worstDay.date) : "No trading days"}
      />
    </section>
  );
}

export function MoreMetrics({ report }: { report: PerformanceReport }) {
  const m = report.metrics;
  const c = report.currency;
  const brokerage =
    isNumber(m.brokerage_cost) || isNumber(m.brokerage_gst_cost)
      ? (m.brokerage_cost ?? 0) + (m.brokerage_gst_cost ?? 0)
      : null;
  const rows: { term: string; value: string; title?: string; hint?: string }[] = [
    { term: "Sortino", value: num(m.sortinoRatio), hint: "Needs capital" },
    { term: "Recovery factor", value: num(m.recoveryFactor), hint: "Total returns ÷ max drawdown" },
    { term: "Annual volatility", value: pct(m.annualVolatilityPct), hint: "Needs capital" },
    {
      term: "Slippage cost",
      value: money(m.slippage_cost, c),
      title: isNumber(m.slippage_cost) ? exact(m.slippage_cost, c) : undefined,
      hint: "Fills against the signal price",
    },
    {
      term: "Transaction costs",
      value: money(m.transaction_cost, c),
      title: isNumber(m.transaction_cost) ? exact(m.transaction_cost, c) : undefined,
      hint: report.basis === "gross" ? "Net basis only" : "Taxes and exchange fees",
    },
    {
      term: "Brokerage",
      value: money(brokerage, c),
      title: isNumber(brokerage) ? exact(brokerage, c) : undefined,
      hint: report.basis === "gross" ? "Net basis only" : "With GST",
    },
    { term: "Period", value: m.period ? m.period.replace(" to ", " → ") : "—" },
  ];
  return (
    <details className="pf-more">
      <summary>More metrics</summary>
      <dl className="pf-more-grid">
        {rows.map((row) => (
          <div key={row.term}>
            <dt>{row.term}</dt>
            <dd title={row.title}>{row.value}</dd>
            {row.value === "—" && row.hint ? <dd className="pf-faint">{row.hint}</dd> : null}
          </div>
        ))}
      </dl>
    </details>
  );
}

const BREAKDOWN: { key: keyof PerformanceReport["charges"]["breakdown"]; label: string }[] = [
  { key: "stt", label: "STT / CTT" },
  { key: "stamp", label: "Stamp duty" },
  { key: "exchange", label: "Exchange charges" },
  { key: "sebi", label: "SEBI fee" },
  { key: "tradingFee", label: "Delta trading fee" },
  { key: "gst", label: "GST" },
  { key: "brokerageFee", label: "Brokerage" },
  { key: "brokerageGst", label: "GST on brokerage" },
];

export function ChargesCard({
  report,
  onToggle,
  onReset,
  onBrokerage,
}: {
  report: PerformanceReport;
  onToggle: (key: PerformanceChargeKey) => void;
  onReset: () => void;
  onBrokerage: () => void;
}) {
  const charges = report.charges;
  const c = report.currency;
  const net = report.basis === "net";
  const off = new Set(charges.excluded ?? []);
  const items = BREAKDOWN.filter((item) => isNumber(charges.breakdown[item.key]) && charges.breakdown[item.key] !== 0);
  const flowCharge = isNumber(charges.charges) ? -charges.charges : null;
  const whatIf = off.size > 0;
  return (
    <section className="pf-card pf-charges" aria-labelledby="pf-charges-title">
      <div className="pf-card-head">
        <h2 id="pf-charges-title">Charges</h2>
        <span className="pf-faint">
          {plural(charges.orders, "executed order")}
          {isNumber(charges.chargesPctOfGross) ? ` · ${pct(charges.chargesPctOfGross)} of gross` : ""}
        </span>
        <span className="pf-charges-tools">
          <BrokerageButton onChanged={onBrokerage} />
        </span>
      </div>
      <div className="pf-flow">
        <div>
          <span>Gross P&amp;L</span>
          <strong data-tone={toneFor(charges.gross)} title={exact(charges.gross, c)}>
            {money(charges.gross, c)}
          </strong>
        </div>
        <span className="pf-flow-op" aria-hidden="true">
          −
        </span>
        <div>
          <span>{whatIf ? "Charges counted" : "Charges"}</span>
          <strong data-tone={toneFor(flowCharge)} title={exact(charges.charges, c)}>
            {money(charges.charges, c)}
          </strong>
        </div>
        <span className="pf-flow-op" aria-hidden="true">
          =
        </span>
        <div>
          <span>{whatIf ? "Net P&L (what-if)" : "Net P&L"}</span>
          <strong data-tone={toneFor(charges.net)} title={exact(charges.net, c)}>
            {money(charges.net, c)}
          </strong>
        </div>
      </div>
      {items.length > 0 ? (
        <>
          <p className="pf-faint pf-charges-hint">
            {net
              ? "Switch a charge off to see how the results would have looked without it. Every metric, chart and table follows."
              : "Gross P&L leaves every charge out. Switch to Net of charges to choose which ones count."}
          </p>
          <ul className="pf-breakdown pf-breakdown-toggles">
            {items.map((item) => {
              const counted = !off.has(item.key);
              return (
                <li key={item.key} data-off={!counted || !net || undefined}>
                  <label>
                    <input
                      type="checkbox"
                      checked={counted && net}
                      disabled={!net}
                      onChange={() => onToggle(item.key)}
                    />
                    <span>{item.label}</span>
                  </label>
                  <span className="pf-breakdown-value" title={exact(charges.breakdown[item.key], c)}>
                    {money(charges.breakdown[item.key], c)}
                  </span>
                </li>
              );
            })}
          </ul>
        </>
      ) : (
        <p className="pf-faint">No charges on these trades.</p>
      )}
      {whatIf && (
        <div className="pf-whatif" role="status">
          <span>
            What-if without {items.filter((item) => off.has(item.key)).map((item) => item.label).join(", ") || "the selected charges"}:{" "}
            net {money(charges.net, c)} instead of {money(charges.actualNet, c)} (
            {money(charges.excludedAmount, c)} added back).
          </span>
          <Button type="button" size="sm" variant="ghost" onClick={onReset}>
            Count every charge
          </Button>
        </div>
      )}
      {charges.estimated && (
        <p className="pf-note">
          Some charges are estimated from the published rate card; the broker&apos;s contract note may differ slightly.
        </p>
      )}
    </section>
  );
}
