"use client";

import { useEffect, useMemo, useState, type MouseEvent } from "react";

import { legsPath, type LegOut, type LegRow, type MarketGroup, type StrategyOut } from "@/lib/api";
import { shownCurrency, shownPnl } from "@/lib/display-currency";
import { accountPnl, holdsOn, legForAccount, openOn } from "@/lib/fills";
import { PNL_VIEW_SHORT, useMonitor, usePnlView } from "@/lib/monitor";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { BrokerMark } from "./broker-mark";
import { MultiplierEdit } from "./multiplier-edit";
import { useDeltaView } from "./funds";
import { LiveBadge } from "./compact-ui";
import { ChevronIcon, PnlIcon } from "./icons";
import { LegStats, LegTable, sortLegs, useLegList, useLiveLegs } from "./leg-table";
import { MtmButton } from "./mtm-dialog";
import { OpenFills } from "./open-fills";
import { SortButton } from "./sortable";
import { isLiveKind, ServicesStrip } from "./strategy-badges";
import { SelectAll, StrategyBulk } from "./strategy-bulk";
import { StrategyControls } from "./strategy-controls";
import { StrategyLink } from "./strategy-popup";
import {
  lots,
  Money,
  needsAttention,
  PAPER_BROKER,
  phaseOf,
  StatusText,
  strategyView,
  type StrategyView,
} from "./strategy-status";
import { ButtonLink, EmptyState, Notice, Skeleton } from "./ui";

const POLL_MS = 30_000;
const LEGS_FALLBACK_MS = 2_000;
const CLOSED_SHOWN = 3;
const OPEN_KEY = "volrix.strategies.expanded";

function readExpanded(): string[] {
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(OPEN_KEY) ?? "[]");
    return Array.isArray(value)
      ? value
          .filter((item): item is number | string => typeof item === "number" || typeof item === "string")
          .map(String)
      : [];
  } catch {
    return [];
  }
}

function saveExpanded(ids: string[]) {
  try {
    window.localStorage.setItem(OPEN_KEY, JSON.stringify(ids));
  } catch {}
}

export function useExpanded(): [Set<string>, (id: string) => void] {
  const [ids, setIds] = useState<string[]>([]);
  useEffect(() => {
    const stored = readExpanded();
    if (stored.length === 0) return;
    const timer = window.setTimeout(() => setIds(stored), 0);
    return () => window.clearTimeout(timer);
  }, []);
  const toggle = (id: string) =>
    setIds((current) => {
      const next = current.includes(id) ? current.filter((item) => item !== id) : [...current, id];
      saveExpanded(next);
      return next;
    });
  return [new Set(ids), toggle];
}

export function StrategyLegs({ view, accountId }: { view: Pick<StrategyView, "id" | "name">; accountId?: number }) {
  const monitor = useMonitor();
  const live = useLiveLegs(view.id);
  const fetched = useLegList(live === null ? legsPath({ strategy_id: view.id }) : null);
  usePolling(fetched.reload, live === null ? LEGS_FALLBACK_MS : null);
  const [all, setAll] = useState(false);
  const source: LegRow[] | undefined = live ?? fetched.data?.legs;
  const legs =
    accountId === undefined || !source
      ? source
      : source.filter((leg) => holdsOn(leg, accountId)).map((leg) => legForAccount(leg, accountId));
  if (!legs) return <div className="strat-legs strat-legs-loading">Loading legs…</div>;
  const ordered = sortLegs(legs);
  const open = ordered.filter((leg) => !leg.final);
  const closed = ordered.filter((leg) => leg.final);
  const shown = [...open, ...(all ? closed : closed.slice(0, CLOSED_SHOWN))];
  function changed(leg?: LegOut) {
    if (leg) monitor.refresh();
    if (live === null) fetched.reload();
  }
  return (
    <div className="strat-legs" data-account={accountId !== undefined || undefined} onClick={(event) => event.stopPropagation()}>
      {legs.length === 0 ? (
        <p className="strat-legs-empty">No legs today{accountId !== undefined ? " in this account" : ""}.</p>
      ) : (
        <>
          <div className="strat-legs-bar">
            <LegStats legs={legs} />
            {closed.length > CLOSED_SHOWN && (
              <button type="button" className="link-button" onClick={() => setAll((value) => !value)}>
                {all ? "Fewer closed" : `All ${closed.length} closed`}
              </button>
            )}
          </div>
          <LegTable legs={shown} onChanged={changed} label={`Legs of ${view.name}`} sortId="strategy-legs" />
        </>
      )}
    </div>
  );
}

export function timeframeLabel(minutes: number): string {
  if (minutes % 60 === 0) return `${minutes / 60} h`;
  return `${minutes} min`;
}

export function underlyingLabel(strategy: Pick<StrategyOut, "params">): string {
  const { symbol, segment } = strategy.params;
  if (segment === "DELTA_FO") return `${symbol} · Delta`;
  if (segment === "MCX_FO") return `${symbol} · MCX`;
  return symbol;
}

type MarketFilter = "all" | MarketGroup;
type StatusFilter = "all" | "running" | "waiting" | "stopped" | "attention";
type ModeFilter = "all" | "live" | "paper";
type SortKey = "status" | "name" | "accounts" | "legs" | "today";

const MARKETS: { value: MarketFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "indices", label: "Indices" },
  { value: "stocks", label: "Stocks F&O" },
  { value: "mcx", label: "MCX" },
  { value: "delta", label: "Delta" },
];

const MODES: { value: ModeFilter; label: string }[] = [
  { value: "all", label: "Live + paper" },
  { value: "live", label: "Live" },
  { value: "paper", label: "Paper" },
];

const MODE_TEST: Record<ModeFilter, (view: StrategyView) => boolean> = {
  all: () => true,
  live: (view) => isLiveKind(view.kind),
  paper: (view) => view.kind === "paper" || view.kind === "live_paper",
};

const STATUSES: { value: StatusFilter; label: string; hint: string }[] = [
  { value: "all", label: "All", hint: "Every strategy" },
  { value: "running", label: "Running", hint: "Trading now: running, starting, stopping or with entries paused" },
  { value: "waiting", label: "Waiting", hint: "Started, waiting for its market to open or done for today" },
  { value: "stopped", label: "Stopped", hint: "Not running, including crashed" },
  { value: "attention", label: "Needs attention", hint: "Crashed, legs that need attention or account problems" },
];

const STATUS_TEST: Record<StatusFilter, (view: StrategyView) => boolean> = {
  all: () => true,
  running: (view) => phaseOf(view) === "running",
  waiting: (view) => phaseOf(view) === "waiting",
  stopped: (view) => phaseOf(view) === "stopped",
  attention: needsAttention,
};

const PHASE_ORDER = { running: 0, waiting: 1, stopped: 2 } as const;

const SORT_COLUMNS: SortColumns<StrategyView, SortKey> = {
  status: (view) => PHASE_ORDER[phaseOf(view)],
  name: (view) => view.name,
  accounts: (view) =>
    view.mode === "paper" ? "Paper" : view.accounts.map((account) => account.label).join(", ") || null,
  legs: (view) => view.open + view.waiting || null,
  today: (view) => view.today,
};

const SORT_OPTIONS: { value: string; label: string }[] = [
  { value: "", label: "Name (default)" },
  { value: "status:asc", label: "Status, running first" },
  { value: "status:desc", label: "Status, stopped first" },
  { value: "name:asc", label: "Name, A to Z" },
  { value: "name:desc", label: "Name, Z to A" },
  { value: "accounts:asc", label: "Accounts, A to Z" },
  { value: "accounts:desc", label: "Accounts, Z to A" },
  { value: "legs:desc", label: "Open legs, most first" },
  { value: "legs:asc", label: "Open legs, fewest first" },
  { value: "today:desc", label: "P&L, highest first" },
  { value: "today:asc", label: "P&L, lowest first" },
];

function byName(a: StrategyView, b: StrategyView): number {
  return a.name.localeCompare(b.name);
}

function AccountChips({ view }: { view: StrategyView }) {
  if (view.accounts.length === 0) {
    return (
      <span className="strat-chips">
        <span className="strat-chip" data-tone="danger">
          No account
        </span>
      </span>
    );
  }
  return (
    <span className="strat-chips">
      {view.accounts.map((account) => {
        const off = !account.enabled;
        const out = account.enabled && !account.loggedIn;
        const each = `${account.multiplier} lot${account.multiplier === 1 ? "" : "s"} per strategy lot`;
        return (
          <span
            key={account.id}
            className="strat-chip"
            data-tone={out ? "danger" : off ? "off" : undefined}
            title={`${account.label}: ${each}${off ? ". Takes no new entries" : out ? ". Not logged in" : ""}`}
          >
            <BrokerMark broker={account.broker} size="sm" />
            {account.label}
            <MultiplierEdit
              strategyId={view.id}
              accountId={account.id}
              label={account.label}
              value={account.multiplier}
              running={view.desiredState === "running"}
              openLots={account.openLots ?? 0}
            />
          </span>
        );
      })}
    </span>
  );
}

type AccountEntry = StrategyView["accounts"][number];

function accountState(account: AccountEntry): { text: string; tone?: "danger" | "off" } {
  if (account.errors.length > 0) return { text: "Broker error", tone: "danger" };
  if (!account.enabled) return { text: "No new entries", tone: "off" };
  if (!account.loggedIn) return { text: "Logged out", tone: "danger" };
  return { text: "Logged in" };
}

function AccountEntries({
  view,
  expanded,
  onToggle,
}: {
  view: StrategyView;
  expanded: Set<string>;
  onToggle: (key: string) => void;
}) {
  const legs = useLiveLegs(view.id) ?? [];
  const [pnlView] = usePnlView();
  return (
    <ul className="strat-pa" aria-label={`${view.name} per account`}>
      {view.accounts.map((account) => {
        const key = `${view.id}:${account.id}`;
        const open = expanded.has(key);
        const state = accountState(account);
        const openLegs = account.openLegs ?? legs.filter((leg) => openOn(leg, account.id)).length;
        const today =
          account.today ??
          legs.reduce((sum, leg) => {
            const row = leg.accounts.find((item) => item.account_id === account.id);
            return row ? sum + (accountPnl(leg, row) ?? 0) : sum;
          }, 0);
        return (
          <li key={account.id} data-open={open || undefined}>
            <div
              className="strat-pa-row"
              data-off={!account.enabled || undefined}
              onClick={(event) => {
                if ((event.target as HTMLElement).closest("a, button")) return;
                onToggle(key);
              }}
            >
              <span className="strat-pa-state" data-tone={state.tone}>
                <span className="strat-dot" aria-hidden="true" />
                {state.text}
              </span>
              <span className="strat-pa-name">
                <button
                  type="button"
                  className="strat-row-toggle"
                  aria-expanded={open}
                  aria-label={`${open ? "Hide" : "Show"} legs of ${view.name} in ${account.label}`}
                  title={open ? "Hide this account's legs" : "Show this account's legs and fills"}
                  onClick={() => onToggle(key)}
                >
                  <ChevronIcon size={14} />
                </button>
                <BrokerMark broker={account.broker} size="sm" />
                <span className="strat-pa-label">{account.label}</span>
                <MultiplierEdit
                  strategyId={view.id}
                  accountId={account.id}
                  label={account.label}
                  value={account.multiplier}
                  running={view.desiredState === "running"}
                  openLots={account.openLots ?? 0}
                />
              </span>
              <OpenFills legs={legs} accountId={account.id} />
              <span className="strat-row-legs" title={`Open legs in ${account.label}`}>
                <small className="strat-row-label">Legs</small>
                {openLegs > 0 ? openLegs : <span className="strat-money-none">—</span>}
              </span>
              <span className="strat-row-pnl">
                <small className="strat-row-label">{PNL_VIEW_SHORT[pnlView]}</small>
                <MtmButton
                  className="mtm-figure"
                  label={`MTM chart of ${view.name} in ${account.label}`}
                  open={{
                    specs: [{ kind: "pair", strategyId: view.id, accountId: account.id }],
                    mode: account.broker === PAPER_BROKER ? "paper" : "live",
                    currency: view.currency,
                  }}
                >
                  <PnlIcon size={13} />
                  <Money value={today} currency={view.currency} />
                </MtmButton>
              </span>
            </div>
            {open && <StrategyLegs view={view} accountId={account.id} />}
          </li>
        );
      })}
    </ul>
  );
}

function Row({
  view,
  onChanged,
  expanded,
  onToggle,
  selected,
  onSelect,
}: {
  view: StrategyView;
  onChanged: () => void;
  expanded: Set<string>;
  onToggle: (key: string) => void;
  selected: boolean;
  onSelect: (id: number) => void;
}) {
  const [pnlView] = usePnlView();
  const href = `/strategies/${view.id}`;
  const issue = needsAttention(view);
  const key = String(view.id);
  const split = view.accounts.length > 1;
  const toggleKey = split ? `${key}:folded` : key;
  const open = split ? !expanded.has(toggleKey) : expanded.has(key);
  const what = split ? "accounts" : "legs";

  function onClick(event: MouseEvent<HTMLDivElement>) {
    const target = event.target as HTMLElement;
    if (target.closest("a, button, input, label, select, [role='menu'], .strat-confirm-slot")) return;
    onToggle(toggleKey);
  }

  return (
    <li className="strat-item" data-open={open || undefined} data-split={split || undefined}>
      <div className="strat-row" onClick={onClick} data-attention={issue || undefined} data-mode={view.mode}>
        <span className="strat-row-name">
          <input
            type="checkbox"
            className="bulk-check"
            aria-label={`Select ${view.name}`}
            checked={selected}
            onChange={() => onSelect(view.id)}
          />
          <button
            type="button"
            className="strat-row-toggle"
            aria-expanded={open}
            aria-label={`${open ? "Hide" : "Show"} ${what} of ${view.name}`}
            title={open ? `Hide ${what}` : `Show ${what}`}
            onClick={() => onToggle(toggleKey)}
          >
            <ChevronIcon size={14} />
          </button>
          <StrategyLink strategyId={view.id} title={`Open ${view.name}`}>
            {view.name}
          </StrategyLink>
          {view.state === "crashed" && view.stateMessage && (
            <span className="strat-row-alert" title={view.stateMessage}>
              {view.stateMessage}
            </span>
          )}
          <span className="strat-row-symbol">{view.symbol}</span>
          {view.attention > 0 && <span className="strat-badge">{view.attention} need attention</span>}
        </span>
        <span className="strat-row-meta">
          <span className="strat-row-status">
            <StatusText view={view} />
          </span>
          {split ? (
            <span className="strat-chips">
              <span className="strat-chip" title="Each account trades with its own fills; see the rows below">
                {view.accounts.length} accounts
              </span>
            </span>
          ) : (
            <AccountChips view={view} />
          )}
        </span>
        <span className="strat-row-legs" title="Open legs">
          <small className="strat-row-label">Legs</small>
          <span>
            {view.open > 0 ? view.open : <span className="strat-money-none">—</span>}
            {view.waiting > 0 && <small title={`${view.waiting} waiting`}> +{view.waiting}</small>}
          </span>
        </span>
        <span className="strat-row-pnl" title={split ? "All accounts together" : undefined}>
          <small className="strat-row-label">{PNL_VIEW_SHORT[pnlView]}</small>
          <MtmButton
            className="mtm-figure"
            label={`MTM chart of ${view.name}`}
            open={{
              specs: [{ kind: "strategy", strategyId: view.id }],
              mode: view.mode === "live" ? "live" : "paper",
              currency: view.currency,
            }}
          >
            <PnlIcon size={13} />
            <Money value={view.today} currency={view.currency} />
          </MtmButton>
        </span>
        <StrategyControls view={view} layout="row" onChanged={onChanged} editHref={`${href}?tab=code`} />
      </div>
      {open && !split && <StrategyLegs view={view} />}
      {open && split && <AccountEntries view={view} expanded={expanded} onToggle={onToggle} />}
    </li>
  );
}

function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: { value: T; label: string; count: number; hint?: string }[];
  onChange: (value: T) => void;
}) {
  return (
    <div className="strat-segmented" role="radiogroup" aria-label={label}>
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          role="radio"
          aria-checked={value === option.value}
          title={option.hint}
          disabled={option.count === 0 && option.value !== "all" && value !== option.value}
          onClick={() => onChange(option.value)}
        >
          {option.label}
          <span className="strat-count">{option.count}</span>
        </button>
      ))}
    </div>
  );
}

export function StrategyList() {
  const [pnlView] = usePnlView();
  const strategies = useApi<StrategyOut[]>("/strategies");
  usePolling(strategies.reload, POLL_MS);
  const monitor = useMonitor();
  const [expanded, toggleExpanded] = useExpanded();
  const [query, setQuery] = useState("");
  const [market, setMarket] = useState<MarketFilter>("all");
  const [status, setStatus] = useState<StatusFilter>("all");
  const [mode, setMode] = useState<ModeFilter>("all");
  const table = useSort("strategies", SORT_COLUMNS);
  const [picked, setPicked] = useState<number[]>([]);

  const views = useMemo(() => {
    const live = new Map((monitor.data?.strategies ?? []).map((item) => [item.id, item]));
    return (strategies.data ?? []).map((strategy) => strategyView(strategy, live.get(strategy.id)));
  }, [strategies.data, monitor.data]);

  const needle = query.trim().toLowerCase();
  const searched = views.filter(
    (view) => !needle || view.name.toLowerCase().includes(needle) || view.symbol.toLowerCase().includes(needle),
  );
  const inMarket = searched.filter((view) => market === "all" || view.market === market);
  const inMode = inMarket.filter((view) => MODE_TEST[mode](view));
  const shown = table.apply(inMode.filter(STATUS_TEST[status]).sort(byName));
  const selected = shown.filter((view) => picked.includes(view.id));

  function pick(id: number) {
    setPicked((current) => (current.includes(id) ? current.filter((item) => item !== id) : [...current, id]));
  }

  function pickAll(all: boolean) {
    const ids = shown.map((view) => view.id);
    setPicked((current) =>
      all ? [...current, ...ids.filter((id) => !current.includes(id))] : current.filter((id) => !ids.includes(id)),
    );
  }

  const marketOptions = MARKETS.map((option) => ({
    ...option,
    count: searched.filter((view) => option.value === "all" || view.market === option.value).length,
  }));
  const modeOptions = MODES.map((option) => ({
    ...option,
    count: inMarket.filter((view) => MODE_TEST[option.value](view)).length,
    hint:
      option.value === "live"
        ? "Live: real orders in your broker accounts"
        : option.value === "paper"
          ? "Paper: trades on the Paper account, alone or next to live accounts"
          : undefined,
  }));
  const statusOptions = STATUSES.map((option) => ({
    ...option,
    count: inMode.filter(STATUS_TEST[option.value]).length,
  }));

  return (
    <>
      <header className="strat-head">
        <h1>Strategies</h1>
        <LiveBadge />
        {views.length > 0 && (
          <ButtonLink href="/strategies/new" variant="primary" size="sm">
            New strategy
          </ButtonLink>
        )}
      </header>
      <ServicesStrip />
      {strategies.error && <Notice tone="danger">{strategies.error.message}</Notice>}
      {strategies.loading && !strategies.data && <Skeleton lines={4} />}
      {strategies.data && views.length === 0 && (
        <EmptyState
          title="No strategies yet"
          action={
            <ButtonLink href="/strategies/new" variant="primary">
              New strategy
            </ButtonLink>
          }
        >
          Add your strategy code, run it on the Paper account, then add a live account when you trust it.
        </EmptyState>
      )}
      {views.length > 0 && (
        <>
          <div className="strat-toolbar">
            <label className="strat-search">
              <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                <circle cx="7" cy="7" r="4.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
                <path d="m10.5 10.5 3 3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
              </svg>
              <input
                type="search"
                placeholder="Search name or symbol"
                aria-label="Search strategies"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </label>
            <Segmented label="Market" value={market} options={marketOptions} onChange={setMarket} />
            <Segmented label="Mode" value={mode} options={modeOptions} onChange={setMode} />
            <label className="strat-sort">
              <span>Sort</span>
              <select
                value={table.sort ? `${table.sort.key}:${table.sort.dir}` : ""}
                onChange={(event) => {
                  const [key, dir] = event.target.value.split(":");
                  table.set(key ? { key: key as SortKey, dir: dir === "desc" ? "desc" : "asc" } : null);
                }}
              >
                {SORT_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <div className="strat-filters" role="radiogroup" aria-label="Status">
            {statusOptions.map((option) => (
              <button
                key={option.value}
                type="button"
                role="radio"
                className="strat-filter-chip"
                aria-checked={status === option.value}
                title={option.hint}
                data-tone={option.value === "attention" && option.count > 0 ? "danger" : undefined}
                onClick={() => setStatus(option.value)}
              >
                {option.label}
                <span className="strat-count">{option.count}</span>
              </button>
            ))}
          </div>
          <StrategyBulk
            shown={shown}
            selected={selected}
            onSelectAll={pickAll}
            onKeep={setPicked}
            onChanged={strategies.reload}
          />
          <section className="strat-list" aria-label="Your strategies">
            <div className="strat-list-head" role="group" aria-label="Sort by">
              <span>
                <SortButton table={table} column="status" plain>
                  Status
                </SortButton>
              </span>
              <span className="bulk-head">
                <SelectAll shown={shown.length} selected={selected.length} onChange={pickAll} className="bulk-head-all" />
                <SortButton table={table} column="name" plain>
                  Strategy
                </SortButton>
              </span>
              <span>
                <SortButton table={table} column="accounts" plain>
                  Accounts
                </SortButton>
              </span>
              <span>
                <SortButton table={table} column="legs" plain end>
                  Legs
                </SortButton>
              </span>
              <span>
                <SortButton table={table} column="today" plain end>
                  {PNL_VIEW_SHORT[pnlView]}
                </SortButton>
              </span>
              <span />
            </div>
            {shown.length === 0 ? (
              <p className="strat-list-empty">No strategy matches.</p>
            ) : (
              <ul>
                {shown.map((view) => (
                  <Row
                    key={view.id}
                    view={view}
                    onChanged={strategies.reload}
                    expanded={expanded}
                    onToggle={toggleExpanded}
                    selected={picked.includes(view.id)}
                    onSelect={pick}
                  />
                ))}
              </ul>
            )}
          </section>
          <TotalsLine views={shown} />
        </>
      )}
    </>
  );
}

function TotalsLine({ views }: { views: StrategyView[] }) {
  const delta = useDeltaView();
  const [pnlView] = usePnlView();
  const add = (map: Map<string, number>, currency: "INR" | "USD", value: number) => {
    const key = shownCurrency(currency, delta);
    map.set(key, (map.get(key) ?? 0) + (shownPnl(value, currency, delta).value ?? 0));
  };
  const open = views.reduce((sum, view) => sum + view.open, 0);
  const sums = { live: new Map<string, number>(), paper: new Map<string, number>() };
  const counts = { live: 0, paper: 0 };
  for (const view of views) {
    const split = view.accounts.filter((account) => account.today !== null);
    if (split.length === 0) {
      const bucket = isLiveKind(view.kind) ? "live" : "paper";
      counts[bucket] += 1;
      if (view.today !== null) add(sums[bucket], view.currency, view.today);
      continue;
    }
    const seen = new Set<"live" | "paper">();
    for (const account of split) {
      const bucket = account.broker === PAPER_BROKER ? "paper" : "live";
      seen.add(bucket);
      add(sums[bucket], view.currency, account.today ?? 0);
    }
    for (const bucket of seen) counts[bucket] += 1;
  }
  const modes = (["live", "paper"] as const)
    .map((mode) => ({ mode, count: counts[mode], totals: [...sums[mode]] }))
    .filter((item) => item.count > 0);
  return (
    <p className="strat-totals">
      <span>{views.length} shown</span>
      <span>{lots(open)} open legs</span>
      {modes.map((item) => (
        <span key={item.mode} className="strat-total" data-mode={item.mode}>
          {item.mode === "live" ? "Live" : "Paper"} {PNL_VIEW_SHORT[pnlView].toLowerCase()}
          {item.totals.length === 0 ? (
            <span className="strat-money-none"> —</span>
          ) : (
            item.totals.map(([currency, value]) => (
              <span key={currency}>
                {" "}
                <Money value={value} currency={currency as "INR" | "USD"} />
              </span>
            ))
          )}
        </span>
      ))}
    </p>
  );
}
