"use client";

import { useState, type FormEvent, type ReactNode } from "react";

import {
  ApiError,
  performanceApi,
  performancePath,
  type PerformanceBasis,
  type PerformanceBuild,
  type PerformanceChargeKey,
  type PerformanceLastBuild,
  type PerformanceMode,
  type PerformanceReport as Report,
  type PerformanceTrade,
} from "@/lib/api";
import { formatAgo, formatIstFull, todayIst } from "@/lib/format";
import { count, money, shiftMonths } from "@/lib/performance";
import { useApi } from "@/lib/use-api";

import { InfoTip, Segmented } from "./compact-ui";
import { DailyBars, EquityChart, MonthlyHeatmap } from "./performance-charts";
import { ContributionCard, type ContributionPick } from "./performance-contribution";
import { ChargesCard, HeadlineMetrics, MoreMetrics } from "./performance-metrics";
import { DrawdownPeriodsTable, CalendarTables } from "./performance-tables";
import { TradesTable } from "./performance-trades";
import { UnattendedButton } from "./performance-unattended";
import { Button, EmptyState, Notice, Skeleton } from "./ui";

type Range = "1m" | "3m" | "6m" | "1y" | "all";

const RANGES: { value: Range; label: string; months: number | null }[] = [
  { value: "1m", label: "1M", months: 1 },
  { value: "3m", label: "3M", months: 3 },
  { value: "6m", label: "6M", months: 6 },
  { value: "1y", label: "1Y", months: 12 },
  { value: "all", label: "All", months: null },
];

const MODE_LABEL: Record<PerformanceMode, string> = { live: "Live", paper: "Paper" };

function Card({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="pf-card">
      <div className="pf-card-head">
        <h2>{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

function CapitalControl({
  report,
  strategyId,
  accountId,
  onSaved,
}: {
  report: Report;
  strategyId: number | null;
  accountId: number | null;
  onSaved: () => void;
}) {
  const [draft, setDraft] = useState(report.capital_saved ? String(report.capital_saved) : "");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const value = draft.trim() === "" ? null : Number(draft);
  const invalid = value !== null && (!Number.isFinite(value) || value < 0);
  const unchanged = (value || null) === (report.capital_saved || null);

  async function save(next: number | null) {
    setBusy(true);
    setProblem(null);
    try {
      await performanceApi.saveCapital({
        strategy_id: strategyId,
        account_id: accountId,
        mode: report.mode,
        currency: report.currency,
        capital: next,
      });
      if (next === null) setDraft("");
      onSaved();
    } catch (error) {
      setProblem(error instanceof ApiError ? error.message : "Couldn't save the capital.");
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!invalid) void save(value || null);
  }

  return (
    <form className="pf-capital" onSubmit={submit}>
      <label htmlFor="pf-capital-input">Capital</label>
      <span className="pf-capital-input">
        <span aria-hidden="true">{report.currency === "USD" ? "$" : "₹"}</span>
        <input
          id="pf-capital-input"
          inputMode="decimal"
          placeholder="Not set"
          value={draft}
          aria-invalid={invalid || undefined}
          onChange={(event) => setDraft(event.target.value.replace(/[, ]/g, ""))}
        />
      </span>
      <Button type="submit" size="sm" busy={busy} disabled={invalid || unchanged}>
        Apply
      </Button>
      {report.capital_saved ? (
        <button type="button" className="pf-link" disabled={busy} onClick={() => void save(null)}>
          Clear
        </button>
      ) : null}
      {problem && <span className="field-error">{problem}</span>}
    </form>
  );
}

function BuildFooter({
  lastBuild,
  pending,
  onBuilt,
}: {
  lastBuild: PerformanceLastBuild | null;
  pending?: number;
  onBuilt: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<PerformanceBuild | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const shown = result ?? lastBuild;

  async function build() {
    setBusy(true);
    setProblem(null);
    try {
      setResult(await performanceApi.build(false));
      onBuilt();
    } catch (error) {
      setProblem(error instanceof ApiError ? error.message : "Couldn't build the trade book.");
    } finally {
      setBusy(false);
    }
  }

  const parts = shown
    ? [
        `${count(shown.built)} new`,
        `${count(shown.updated)} updated`,
        `${count(shown.unchanged)} unchanged`,
        shown.skipped ? `${count(shown.skipped)} skipped` : null,
        shown.mismatches ? `${count(shown.mismatches)} mismatched` : null,
        `${count(shown.broker_checked)} checked with the broker`,
      ].filter(Boolean)
    : [];

  return (
    <footer className="pf-footer">
      <div className="pf-footer-text">
        <p>
          {result ? (
            <strong>Built just now</strong>
          ) : lastBuild ? (
            <>
              Last built <span title={formatIstFull(lastBuild.at)}>{formatAgo(lastBuild.at)}</span>
            </>
          ) : (
            "Not built yet"
          )}
          {parts.length > 0 && <span className="pf-faint"> · {parts.join(" · ")}</span>}
        </p>
        {pending !== undefined && pending > 0 && !result && (
          <p className="pf-faint">
            {count(pending)} closed {pending === 1 ? "leg is" : "legs are"} waiting for the next build.
          </p>
        )}
        {shown && shown.skipped_legs.length > 0 && (
          <details className="pf-skipped">
            <summary>Skipped legs</summary>
            <ul>
              {shown.skipped_legs.map((leg) => (
                <li key={`${leg.leg_uid}-${leg.account_id}`}>
                  <span className="mono">{leg.leg_uid}</span> · account {leg.account_id}: {leg.reason}
                </li>
              ))}
            </ul>
          </details>
        )}
        {problem && <p className="field-error">{problem}</p>}
      </div>
      <Button size="sm" busy={busy} busyLabel="Building…" onClick={() => void build()}>
        Build now
      </Button>
    </footer>
  );
}

export function PerformanceReport({
  strategyId = null,
  accountId = null,
  pending,
  onBuilt,
  onPick,
}: {
  strategyId?: number | null;
  accountId?: number | null;
  pending?: number;
  onBuilt?: () => void;
  onPick?: (pick: ContributionPick) => void;
}) {
  const [mode, setMode] = useState<PerformanceMode | null>(null);
  const [currency, setCurrency] = useState<string | null>(null);
  const [basis, setBasis] = useState<PerformanceBasis>("net");
  const [exclude, setExclude] = useState<PerformanceChargeKey[]>([]);
  const [range, setRange] = useState<Range>("all");
  const months = RANGES.find((item) => item.value === range)?.months ?? null;
  const start = months ? shiftMonths(todayIst(), months) : null;
  const scope = { strategy_id: strategyId, account_id: accountId, start };
  const report = useApi<Report>(performancePath("report", { ...scope, mode, currency, basis, exclude }));
  const data = report.data;
  const trades = useApi<PerformanceTrade[]>(
    data ? performancePath("trades", { ...scope, mode: data.mode, currency: data.currency }) : null,
  );

  function reload() {
    report.reload();
    trades.reload();
  }

  function built() {
    reload();
    onBuilt?.();
  }

  if (report.error && !data) return <Notice tone="danger">{report.error.message}</Notice>;
  if (!data) return <Skeleton lines={8} />;

  const capital = data.capital !== null && data.capital > 0;
  const recon = data.recon;
  const empty = data.trades === 0;

  return (
    <div className="pf">
      <div className="pf-toolbar">
        <div className="pf-toolbar-row">
          {data.modes.length > 1 && (
            <Segmented
              label="Mode"
              value={data.mode}
              options={data.modes.map((item) => ({ value: item, label: MODE_LABEL[item] }))}
              onChange={(next) => {
                setMode(next);
                setCurrency(null);
              }}
            />
          )}
          {data.modes.length === 1 && <span className="pf-chip">{MODE_LABEL[data.mode]}</span>}
          {data.currencies.length > 1 && (
            <Segmented
              label="Currency"
              value={data.currency}
              options={data.currencies.map((item) => ({ value: item, label: item }))}
              onChange={setCurrency}
            />
          )}
          {data.currencies.length <= 1 && <span className="pf-chip">{data.currency}</span>}
          {data.usd_inr !== null && (
            <span className="pf-faint" title="Settings → Funds sets which currency Delta Exchange is shown in">
              Delta at $1 = ₹{data.usd_inr}
            </span>
          )}
          <span className="pf-basis">
            <Segmented
              label="P&L basis"
              value={basis}
              options={[
                { value: "net", label: "Net of charges", hint: "After taxes, exchange fees and brokerage" },
                { value: "gross", label: "Gross", hint: "Before taxes, exchange fees and brokerage" },
              ]}
              onChange={setBasis}
            />
            <InfoTip label="About the P&L basis">
              Net subtracts taxes, exchange fees and brokerage from every trade. Gross leaves them out, which is
              useful when comparing with results that don&apos;t include charges.
            </InfoTip>
          </span>
          <Segmented
            label="Date range"
            value={range}
            options={RANGES.map((item) => ({
              value: item.value,
              label: item.label,
              hint: item.months ? `Trades that closed in the last ${item.months} months` : "Every closed trade",
            }))}
            onChange={setRange}
          />
          <span className="pf-toolbar-end">
            <UnattendedButton onChanged={built} />
          </span>
        </div>
        <div className="pf-toolbar-row">
          <CapitalControl
            key={`${data.mode}-${data.currency}-${data.capital_saved ?? ""}`}
            report={data}
            strategyId={strategyId}
            accountId={accountId}
            onSaved={report.reload}
          />
          {!capital && !empty && (
            <span className="pf-hint">Return %, Sharpe, Sortino, Calmar and CAGR need a capital.</span>
          )}
          {report.loading && <span className="pf-hint">Updating…</span>}
        </div>
      </div>

      {report.error && <Notice tone="warning">Couldn&apos;t refresh the report: {report.error.message}</Notice>}

      {empty ? (
        <EmptyState title={range === "all" ? "No closed trades yet" : "No closed trades in this range"}>
          {range === "all"
            ? "Trades are built from closed legs after each market day."
            : "Pick a longer range, or All, to see earlier trades."}
        </EmptyState>
      ) : (
        <>
          <HeadlineMetrics report={data} />
          <MoreMetrics report={data} />
          <ChargesCard
            report={data}
            onToggle={(key) =>
              setExclude((current) =>
                current.includes(key) ? current.filter((item) => item !== key) : [...current, key].sort(),
              )
            }
            onReset={() => setExclude([])}
            onBrokerage={reload}
          />
          <ContributionCard report={data} onPick={onPick} />
          <Card
            title="Equity curve"
            aside={
              <span className="pf-faint">
                {data.basis === "net" ? "Net of charges" : "Gross"} · {money(data.metrics.totalReturns, data.currency)}
              </span>
            }
          >
            <EquityChart report={data} />
          </Card>
          <Card title="Daily P&L">
            <DailyBars report={data} />
          </Card>
          <Card title="Monthly returns" aside={<span className="pf-faint">{capital ? "% of capital in brackets" : "Add a capital for %"}</span>}>
            <MonthlyHeatmap report={data} />
          </Card>
          <CalendarTables report={data} />
          <Card title="Drawdown periods">
            <DrawdownPeriodsTable report={data} />
          </Card>
          <Card
            title="Trades"
            aside={
              <span className="pf-faint">
                {count(data.trades)} trades
                {recon.matched ? ` · ${count(recon.matched)} matched` : ""}
                {recon.checked ? ` · ${count(recon.checked)} checked` : ""}
                {recon.mismatch ? <span data-tone="neg"> · {count(recon.mismatch)} mismatched</span> : ""}
              </span>
            }
          >
            {trades.error && !trades.data && <Notice tone="danger">{trades.error.message}</Notice>}
            {!trades.data && !trades.error && <Skeleton lines={4} />}
            {trades.data && <TradesTable trades={trades.data} />}
          </Card>
        </>
      )}

      <BuildFooter lastBuild={data.last_build} pending={pending} onBuilt={built} />
    </div>
  );
}
