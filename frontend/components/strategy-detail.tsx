"use client";

import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useState } from "react";

import { ApiError, strategiesApi, strategyPath, type RunOut, type StrategyDetail, type StrategyOut } from "@/lib/api";
import { formatIstFull, formatIstMoment } from "@/lib/format";
import { PNL_VIEW_SHORT, useMonitor, usePnlView } from "@/lib/monitor";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { LiveBadge } from "./compact-ui";
import { LEVELS_CHECK } from "./leg-format";
import { MtmButton } from "./mtm-dialog";
import { StrategyPerformance } from "./performance-page";
import { LegsView } from "./positions";
import { SortHeader } from "./sortable";
import { StrategyAccounts } from "./strategy-accounts";
import { ModeBadge, ServicesStrip, strategyStateOf } from "./strategy-badges";
import { StrategyControls, strategyActions } from "./strategy-controls";
import { StrategyEditor } from "./strategy-editor";
import { timeframeLabel, underlyingLabel } from "./strategy-list";
import { StrategyLogs } from "./strategy-logs";
import { isActive, Money, runPlanOf, StatusText, strategyView, type StrategyView } from "./strategy-status";
import { PnlIcon } from "./icons";
import { EmptyState, Notice, PageHeader, Skeleton, StatusPill, Switch } from "./ui";

const STATUS_POLL_MS = 30_000;

type Tab = "legs" | "performance" | "logs" | "runs" | "code";

const TABS: { value: Tab; label: string }[] = [
  { value: "legs", label: "Legs" },
  { value: "performance", label: "Performance" },
  { value: "logs", label: "Logs" },
  { value: "runs", label: "Runs" },
  { value: "code", label: "Code" },
];

const ROUTINE = /^(Running since|Stopped by the user)/;
const MARKET_CLOSED = /^Market closed/;

function AutorunSwitch({ strategy, onChanged }: { strategy: StrategyOut; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const autorun = strategy.autorun !== false;

  async function change(next: boolean) {
    setBusy(true);
    setProblem(null);
    try {
      await strategiesApi.update(strategy.id, { autorun: next });
      onChanged();
    } catch (error) {
      setProblem(error instanceof ApiError ? error.message : "Couldn't change autorun.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <span
      className="set-control"
      title={
        problem ??
        `${autorun ? "On: once started, it runs every run day of its schedule until you stop it." : "Off, for every session until you turn it on: each Start runs one session, then it stops by itself."}${
          strategy.desired_state === "running" ? "" : " It never starts the strategy by itself: press Start."
        }`
      }
    >
      <Switch
        id={`strategy-${strategy.id}-autorun`}
        checked={autorun}
        disabled={busy}
        onChange={change}
        label={autorun ? "Autorun on · every run day" : "Autorun off · stops after each session"}
      />
    </span>
  );
}

function Hero({ strategy, view, onChanged }: { strategy: StrategyOut; view: StrategyView; onChanged: () => void }) {
  const [pnlView] = usePnlView();
  const active = isActive(view);
  const plan = runPlanOf(strategy);
  const planned = Boolean(plan && strategy.next_session);
  const routine = (text: string) => ROUTINE.test(text) || (planned && MARKET_CLOSED.test(text));
  const message = view.stateMessage && !routine(view.stateMessage) ? view.stateMessage : null;
  const loggedOut = view.mode === "live" ? view.accounts.filter((a) => a.enabled && !a.loggedIn) : [];
  const levelsCheck = LEVELS_CHECK[strategy.execution.levels_check];
  const facts: { term: string; value: string; full?: string | null; mono?: boolean }[] = [
    { term: active ? "Run" : "Last run", value: strategy.run_id ?? "—", mono: true },
    { term: "Started", value: formatIstMoment(strategy.started_at), full: strategy.started_at },
    ...(!active ? [{ term: "Stopped", value: formatIstMoment(strategy.stopped_at), full: strategy.stopped_at }] : []),
    { term: "Last candle", value: formatIstMoment(strategy.last_candle), full: strategy.last_candle },
  ];
  return (
    <section className="sd-hero" aria-label="Status">
      <div className="sd-hero-main">
        <div className="sd-id">
          <div className="sd-title-row">
            <h1>{view.name}</h1>
            <StatusText view={view} />
          </div>
          <p className="sd-meta">
            <span>{underlyingLabel(strategy)}</span>
            <span>{timeframeLabel(strategy.params.timeframe)}</span>
            <span>{strategy.params.intraday ? "Intraday" : "Positional"}</span>
            <span title={`Stop-loss and target: ${levelsCheck.label}. ${levelsCheck.help}`}>
              <span className="sd-meta-term">SL/TG</span> {levelsCheck.label}
            </span>
            {facts.map((fact) => (
              <span key={fact.term} title={fact.full ? formatIstFull(fact.full) : undefined}>
                <span className="sd-meta-term">{fact.term}</span>{" "}
                <span className={fact.mono ? "mono" : undefined}>{fact.value}</span>
              </span>
            ))}
          </p>
          {plan && (
            <p className="sd-meta sd-plan" data-tone={plan.tone} title={plan.title}>
              <span>{plan.text}</span>
            </p>
          )}
        </div>
        <dl className="sd-numbers">
          <div className="sd-number-main">
            <dt>{PNL_VIEW_SHORT[pnlView]}</dt>
            <dd>
              <MtmButton
                className="mtm-figure"
                label="Open the MTM chart"
                open={{
                  specs: [{ kind: "strategy", strategyId: strategy.id }],
                  mode: view.mode === "live" ? "live" : "paper",
                  currency: view.currency,
                }}
              >
                <Money value={view.today ?? 0} currency={view.currency} />
                <PnlIcon size={14} />
              </MtmButton>
            </dd>
          </div>
          <div>
            <dt>Open</dt>
            <dd>
              <Money value={view.openPnl ?? 0} currency={view.currency} />
            </dd>
          </div>
          <div>
            <dt>Booked</dt>
            <dd>
              <Money value={view.booked ?? 0} currency={view.currency} />
            </dd>
          </div>
          <div>
            <dt>Legs</dt>
            <dd>
              {view.open}
              {view.waiting > 0 && <small title={`${view.waiting} waiting`}> +{view.waiting}</small>}
            </dd>
          </div>
        </dl>
      </div>
      {(message || loggedOut.length > 0 || view.codeError) && (
        <div className="sd-alerts">
          {message && (
            <p className="sd-alert" data-tone={view.state === "crashed" ? "danger" : undefined}>
              {message}
            </p>
          )}
          {loggedOut.length > 0 && (
            <p className="sd-alert" data-tone="danger">
              {loggedOut.map((a) => a.label).join(", ")} logged out: orders there will fail.{" "}
              <Link href="/connections/brokers">Log in</Link>
            </p>
          )}
          {view.codeError && (
            <p className="sd-alert" data-tone="danger">
              Code doesn&apos;t check: {view.codeError}
            </p>
          )}
        </div>
      )}
      <div className="sd-bar">
        <div className="button-row">
          <LiveBadge />
          <AutorunSwitch strategy={strategy} onChanged={onChanged} />
        </div>
        <StrategyControls view={view} layout="page" onChanged={onChanged} />
      </div>
    </section>
  );
}

const RUN_TONE: Record<string, "success" | "danger" | "neutral" | "info"> = {
  running: "success",
  starting: "info",
  waiting: "info",
  stopping: "info",
  crashed: "danger",
};

const RUN_COLUMNS: SortColumns<RunOut> = {
  started: (run) => Date.parse(run.started_at),
  ended: (run) => (run.ended_at ? Date.parse(run.ended_at) : null),
  run: (run) => run.run_id,
  mode: (run) => run.mode,
  state: (run) => strategyStateOf(run.state).label,
  message: (run) => run.message,
};

function RunsTab({
  strategyId,
  active,
  currentRun,
  currency,
}: {
  strategyId: number;
  active: boolean;
  currentRun: string | null;
  currency: "INR" | "USD";
}) {
  const runs = useApi<RunOut[]>(strategyPath(strategyId, "runs"));
  usePolling(runs.reload, active ? 10_000 : null);
  const table = useSort("strategy-runs", RUN_COLUMNS);
  if (runs.error && !runs.data) return <Notice tone="danger">{runs.error.message}</Notice>;
  if (!runs.data) return <Skeleton lines={3} />;
  if (runs.data.length === 0) {
    return <EmptyState title="No runs yet">Every start makes a run, with its own id, mode and outcome.</EmptyState>;
  }
  const previousRun = runs.data[currentRun ? 1 : 0]?.run_id;
  return (
    <div className="table-surface">
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Strategy runs">
        <table className="data-table">
          <thead>
            <tr>
              <SortHeader table={table} column="started">Started</SortHeader>
              <SortHeader table={table} column="ended">Ended</SortHeader>
              <SortHeader table={table} column="run">Run</SortHeader>
              <SortHeader table={table} column="mode">Mode</SortHeader>
              <SortHeader table={table} column="state">State</SortHeader>
              <SortHeader table={table} column="message">Message</SortHeader>
              <th scope="col">
                <span className="visually-hidden">MTM</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {table.apply(runs.data).map((run) => (
              <tr key={run.run_id}>
                <td className="mono" title={formatIstFull(run.started_at)}>
                  {formatIstMoment(run.started_at)}
                </td>
                <td className="mono" title={run.ended_at ? formatIstFull(run.ended_at) : undefined}>
                  {run.ended_at ? formatIstMoment(run.ended_at) : "—"}
                </td>
                <td className="mono">
                  {run.run_id}
                  {run.run_id === currentRun ? (
                    <span className="strat-run-tag" data-current="">
                      Current
                    </span>
                  ) : (
                    run.run_id === previousRun && <span className="strat-run-tag">Previous</span>
                  )}
                </td>
                <td>
                  <ModeBadge mode={run.mode} />
                </td>
                <td>
                  <StatusPill tone={RUN_TONE[run.state] ?? "neutral"}>{strategyStateOf(run.state).label}</StatusPill>
                </td>
                <td className="order-reason">{run.message ?? <span className="muted">—</span>}</td>
                <td className="strat-run-mtm">
                  <MtmButton
                    label={`MTM of run ${run.run_id}`}
                    open={{
                      specs: [
                        {
                          kind: "run",
                          strategyId,
                          runId: run.run_id,
                          mode: run.mode === "paper" ? "paper" : "live",
                          startedAt: run.started_at,
                          endedAt: run.ended_at,
                        },
                      ],
                      mode: run.mode === "paper" ? "paper" : "live",
                      currency,
                    }}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function StrategyDetailPage() {
  const { id } = useParams<{ id: string }>();
  const search = useSearchParams();
  return <StrategyDetailView strategyId={Number(id)} initialTab={search.get("tab")} />;
}

export function StrategyDetailView({
  strategyId,
  initialTab = null,
  popup = false,
}: {
  strategyId: number;
  initialTab?: string | null;
  popup?: boolean;
}) {
  const id = String(strategyId);
  const detail = useApi<StrategyDetail>(strategyPath(id));
  const list = useApi<StrategyOut[]>("/strategies");
  usePolling(list.reload, STATUS_POLL_MS);
  const monitor = useMonitor();
  const [tab, setTab] = useState<Tab>(TABS.some((item) => item.value === initialTab) ? (initialTab as Tab) : "legs");

  if (detail.error && !detail.data) {
    return (
      <>
        <PageHeader title="Strategy" back={popup ? undefined : { href: "/strategies", label: "Strategies" }} />
        <Notice tone="danger">
          {detail.error.status === 404
            ? "This strategy doesn't exist. It may have been deleted."
            : detail.error.message}
        </Notice>
      </>
    );
  }
  if (!detail.data) return <Skeleton lines={6} />;

  const status: StrategyOut = list.data?.find((item) => item.id === detail.data?.id) ?? detail.data;
  const live = monitor.data?.strategies.find((item) => item.id === status.id) ?? null;
  const view = strategyView(status, live);
  const locked = strategyActions(view).locked;

  return (
    <>
      {popup ? (
        <Link className="back-link strat-back strat-popup-full" href={`/strategies/${id}${tab === "legs" ? "" : `?tab=${tab}`}`}>
          Open full page ↗
        </Link>
      ) : (
        <Link className="back-link strat-back" href="/strategies">
          ← Strategies
        </Link>
      )}
      <ServicesStrip />
      {list.error && <Notice tone="warning">Couldn&apos;t refresh the status: {list.error.message}</Notice>}
      <Hero strategy={status} view={view} onChanged={list.reload} />
      <StrategyAccounts strategyId={status.id} strategyName={status.name} live={live} onChanged={list.reload} />

      <div className="section-tabs strategy-detail-tabs" role="tablist" aria-label="Strategy sections">
        {TABS.map((item) => (
          <button
            key={item.value}
            type="button"
            role="tab"
            id={`strategy-tab-${item.value}`}
            aria-selected={tab === item.value}
            aria-controls={`strategy-panel-${item.value}`}
            className="section-tab"
            onClick={() => setTab(item.value)}
          >
            {item.label}
            {item.value === "legs" && view.attention > 0 && <span className="tab-alert">{view.attention}</span>}
            {item.value === "code" && locked && (
              <svg className="strat-lock" viewBox="0 0 16 16" width="12" height="12" aria-label="Locked while running">
                <rect x="3" y="7" width="10" height="7" rx="1.5" fill="currentColor" />
                <path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" fill="none" stroke="currentColor" strokeWidth="1.5" />
              </svg>
            )}
          </button>
        ))}
      </div>

      <div
        role="tabpanel"
        id="strategy-panel-legs"
        aria-labelledby="strategy-tab-legs"
        hidden={tab !== "legs"}
        className="tab-panel"
      >
        {tab === "legs" && <LegsView strategyId={strategyId} initialStatus="all" />}
      </div>
      <div
        role="tabpanel"
        id="strategy-panel-performance"
        aria-labelledby="strategy-tab-performance"
        hidden={tab !== "performance"}
        className="tab-panel"
      >
        {tab === "performance" && <StrategyPerformance strategyId={strategyId} />}
      </div>
      <div
        role="tabpanel"
        id="strategy-panel-logs"
        aria-labelledby="strategy-tab-logs"
        hidden={tab !== "logs"}
        className="tab-panel"
      >
        <StrategyLogs strategyId={strategyId} active={tab === "logs"} />
      </div>
      <div
        role="tabpanel"
        id="strategy-panel-runs"
        aria-labelledby="strategy-tab-runs"
        hidden={tab !== "runs"}
        className="tab-panel"
      >
        {tab === "runs" && (
          <RunsTab
            strategyId={strategyId}
            active={tab === "runs"}
            currentRun={isActive(view) ? status.run_id : null}
            currency={status.currency}
          />
        )}
      </div>
      <div
        role="tabpanel"
        id="strategy-panel-code"
        aria-labelledby="strategy-tab-code"
        hidden={tab !== "code"}
        className="tab-panel"
      >
        <StrategyEditor
          key={detail.data.id}
          initial={detail.data}
          locked={locked}
          onSaved={(saved) => {
            detail.setData(saved);
            list.reload();
          }}
        />
      </div>
    </>
  );
}
