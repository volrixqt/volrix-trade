"use client";

import type { MarketGroup, MonitorStrategy, StrategyKind, StrategyOut } from "@/lib/api";
import type { Currency } from "@/lib/format";

import { KIND_LABEL, ModeBadge, Pnl } from "./strategy-badges";

export type StatusTone = "live" | "paper" | "waiting" | "paused" | "danger" | "busy" | "off";

export type StrategyView = {
  id: number;
  name: string;
  mode: "live" | "paper";
  kind: StrategyKind;
  state: string;
  stateMessage: string | null;
  desiredState: "running" | "stopped";
  entriesPaused: boolean;
  symbol: string;
  segment: string | null;
  market: MarketGroup;
  currency: Currency;
  open: number;
  waiting: number;
  attention: number;
  today: number | null;
  openPnl: number | null;
  booked: number | null;
  accounts: {
    id: number;
    label: string;
    broker: string;
    multiplier: number;
    enabled: boolean;
    loggedIn: boolean;
    openLots: number | null;
    openLegs: number | null;
    today: number | null;
    errors: string[];
  }[];
  codeError: string | null;
};

const INDEX_SYMBOLS = new Set(["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX", "BANKEX", "NIFTYNXT50"]);

export function marketOf(strategy: Pick<StrategyOut, "params">): MarketGroup {
  const { segment, symbol } = strategy.params;
  if (segment === "DELTA_FO") return "delta";
  if (segment === "MCX_FO") return "mcx";
  return INDEX_SYMBOLS.has(symbol) ? "indices" : "stocks";
}

export function calendarSegment(view: Pick<StrategyView, "segment" | "symbol" | "market">): string | null {
  if (view.market === "delta") return null;
  if (view.market === "mcx") return "MCX_FO";
  if (view.segment === "BSE_FO" || view.symbol === "SENSEX" || view.symbol === "BANKEX") return "BSE_FO";
  return "NSE_FO";
}

export const PAPER_BROKER = "paper";

export function kindFromAccounts(accounts: { broker: string | null; enabled: boolean }[]): StrategyKind {
  const enabled = accounts.filter((account) => account.enabled);
  const paper = enabled.some((account) => account.broker === PAPER_BROKER);
  const real = enabled.some((account) => account.broker !== PAPER_BROKER);
  if (real) return paper ? "live_paper" : "live";
  return paper ? "paper" : "none";
}

export function strategyView(strategy: StrategyOut, live?: MonitorStrategy | null): StrategyView {
  const currency: Currency = live?.currency ?? strategy.currency;
  const fallback = currency === "USD" ? strategy.pnl_usd : strategy.pnl;
  const money = live ? live.money[currency] : undefined;
  const liveAccounts = new Map((live?.accounts ?? []).map((account) => [account.account_id, account]));
  const paused = live?.entries_paused ?? (strategy as StrategyOut & { entries_paused?: boolean }).entries_paused;
  return {
    id: strategy.id,
    name: strategy.name,
    mode: live?.mode ?? strategy.execution.mode,
    kind: live?.kind ?? strategy.kind ?? kindFromAccounts(strategy.accounts),
    state: live?.state ?? strategy.state ?? "stopped",
    stateMessage: live ? live.state_message : strategy.state_message,
    desiredState: live?.desired_state ?? strategy.desired_state,
    entriesPaused: Boolean(paused),
    symbol: strategy.params.symbol,
    segment: strategy.params.segment ?? null,
    market: live?.market ?? marketOf(strategy),
    currency,
    open: live?.open_legs ?? strategy.legs.open,
    waiting: live?.waiting_legs ?? strategy.legs.waiting,
    attention: live?.attention ?? strategy.legs.attention,
    today: live ? (money?.total ?? null) : (fallback?.total ?? null),
    openPnl: live ? (money?.open ?? null) : (fallback?.open ?? null),
    booked: live ? (money?.booked ?? null) : (fallback?.booked ?? null),
    accounts: strategy.accounts.map((account) => {
      const row = liveAccounts.get(account.account_id);
      return {
        id: account.account_id,
        label: account.label,
        broker: account.broker,
        multiplier: row?.multiplier ?? account.multiplier,
        enabled: row?.enabled ?? account.enabled,
        loggedIn: row?.logged_in ?? account.connected,
        openLots: row ? row.open_lots : null,
        openLegs: row?.open_legs ?? null,
        today: row ? (row.money[currency]?.total ?? 0) : null,
        errors: row?.errors ?? [],
      };
    }),
    codeError: !strategy.check.ok && strategy.check.errors.length > 0 ? strategy.check.errors[0] : null,
  };
}

const ACTIVE = new Set(["starting", "running", "waiting", "stopping"]);

export function isActive(view: Pick<StrategyView, "state" | "desiredState">): boolean {
  return ACTIVE.has(view.state) || (view.desiredState === "running" && view.state !== "crashed");
}

export function needsAttention(view: StrategyView): boolean {
  if (view.attention > 0 || view.state === "crashed") return true;
  if (view.accounts.some((account) => account.errors.length > 0)) return true;
  return view.mode === "live" && isActive(view) && view.accounts.some((a) => a.enabled && !a.loggedIn);
}

export type Phase = "running" | "waiting" | "stopped";

export function phaseOf(view: Pick<StrategyView, "state" | "desiredState">): Phase {
  if (view.state === "crashed") return "stopped";
  if (view.state === "finished") return view.desiredState === "running" ? "waiting" : "stopped";
  if (view.state === "waiting") return "waiting";
  return isActive(view) ? "running" : "stopped";
}

export type Activity = { running: MonitorStrategy[]; waiting: MonitorStrategy[] };

export function activityOf(strategies: MonitorStrategy[]): Activity {
  const inPhase = (phase: Phase) =>
    strategies.filter(
      (strategy) => phaseOf({ state: strategy.state, desiredState: strategy.desired_state }) === phase,
    );
  return { running: inPhase("running"), waiting: inPhase("waiting") };
}

export function activeOn(accountId: number, strategies: MonitorStrategy[]): MonitorStrategy[] {
  return strategies.filter(
    (strategy) =>
      strategy.running &&
      strategy.accounts.some((link) => link.account_id === accountId && link.linked !== false && link.enabled),
  );
}

export function activeText(count: number, { running, waiting }: Activity): string {
  const text = `${count} active ${count === 1 ? "strategy" : "strategies"}`;
  if (waiting.length === 0 || running.length + waiting.length !== count) return text;
  return `${text} (${running.length} running, ${waiting.length} waiting)`;
}

export function waitingTitle(waiting: MonitorStrategy[]): string {
  return waiting
    .map((strategy) => [strategy.name, strategy.state_message?.split(". ")[0]].filter(Boolean).join(" · "))
    .join("\n");
}

export function statusOf(view: Pick<StrategyView, "mode" | "kind" | "state" | "desiredState" | "entriesPaused">): {
  label: string;
  state: string;
  tone: StatusTone;
} {
  const mode = KIND_LABEL[view.kind];
  const running: StatusTone = view.mode === "live" ? "live" : "paper";
  const of = (state: string, tone: StatusTone) => ({ label: `${mode} · ${state}`, state, tone });
  switch (view.state) {
    case "crashed":
      return of("Crashed", "danger");
    case "starting":
      return of("Starting", "busy");
    case "stopping":
      return of("Stopping", "busy");
    case "waiting":
      return view.entriesPaused ? of("Entries paused", "paused") : of("Waiting for market", "waiting");
    case "running":
      return view.entriesPaused ? of("Entries paused", "paused") : of("Running", running);
    case "finished":
      return of("Done for today", "waiting");
    default:
      if (view.desiredState === "running") return of("Starting", "busy");
      return of("Stopped", "off");
  }
}

export function StatusText({
  view,
}: {
  view: Pick<StrategyView, "mode" | "kind" | "state" | "desiredState" | "entriesPaused">;
}) {
  const status = statusOf(view);
  return (
    <span className="strat-status" data-tone={status.tone} data-mode={view.mode}>
      <ModeBadge kind={view.kind} />
      <span className="strat-dot" aria-hidden="true" />
      {status.state}
    </span>
  );
}

const IST = "Asia/Kolkata";
const planDay = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: IST });
const planClock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: IST });
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export type RunPlan = { tone: "armed" | "once" | "off"; text: string; title: string };

type PlanInput = Pick<StrategyOut, "autorun" | "next_session" | "params" | "desired_state">;

function planMoment(iso: string): string {
  const date = new Date(iso);
  return `${planDay.format(date).replace(",", "")} ${planClock.format(date)}`;
}

function planUntil(iso: string): string {
  const clock = planClock.format(new Date(iso));
  return clock === "00:00" ? "midnight" : clock;
}

function planRule(params: StrategyOut["params"]): string {
  const days = params.trading_days ?? [];
  if (params.trading_days_by === "days") {
    const names = [...days].sort((a, b) => a - b).map((day) => WEEKDAYS[day] ?? "?");
    return names.length > 0 ? `runs ${names.join(", ")}` : "runs on no weekday";
  }
  if (params.trading_days_by === "dte") {
    const values = [...days].map((day) => Math.abs(day)).sort((a, b) => a - b);
    return `runs ${values.join(", ")} day${values.length === 1 && values[0] === 1 ? "" : "s"} to expiry`;
  }
  return "runs every trading day";
}

export function runPlanOf(strategy: PlanInput, now: number = Date.now()): RunPlan | null {
  const autorun = strategy.autorun !== false;
  const next = strategy.next_session ?? null;
  const inSession = next !== null && Date.parse(next.start) <= now;
  if (strategy.desired_state !== "running") {
    if (autorun) return null;
    return {
      tone: "off",
      text: "Autorun off · each Start runs one session, then it stops",
      title: "Autorun is off for every session until you turn it on: each Start runs the strategy for its current or next session only.",
    };
  }
  if (autorun) {
    const when = next ? (inSession ? `in session until ${planUntil(next.end)}` : `next ${planMoment(next.start)}`) : null;
    return {
      tone: "armed",
      text: ["Armed", planRule(strategy.params), when].filter(Boolean).join(" · "),
      title: "Autorun is on: it runs on every trading day of its schedule until you stop it.",
    };
  }
  const when = next ? (inSession ? `this session until ${planUntil(next.end)}` : planMoment(next.start)) : "its next session";
  return {
    tone: "once",
    text: `Runs once · ${when} → stops after`,
    title: "Autorun is off: it stops by itself when this session ends and doesn't start on later days.",
  };
}

export function Money({ value, currency }: { value: number | null; currency: Currency }) {
  if (value === null) return <span className="strat-money-none">—</span>;
  return <Pnl value={value} currency={currency} />;
}

export function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

export function lots(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(2);
}

export function sizing(multiplier: number | null | undefined): string {
  return `${multiplier ?? 1}× lots`;
}
