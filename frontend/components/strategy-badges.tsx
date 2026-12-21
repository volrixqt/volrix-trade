"use client";

import { useEffect, useState } from "react";

import { api, toApiError, type StrategyKind, type StrategyMode, type StrategyServices } from "@/lib/api";
import { type Currency, formatAgo, msToIso, pnlClass } from "@/lib/format";
import { shownPnl } from "@/lib/display-currency";
import { formatMoney } from "@/lib/monitor";
import { usePolling } from "@/lib/use-polling";

import { useDeltaView } from "./funds";
import { Notice, StatusPill, type Tone } from "./ui";

export const KIND_LABEL: Record<StrategyKind, string> = {
  paper: "Paper",
  live: "Live",
  live_paper: "Live + Paper",
  none: "No accounts",
};

export const KIND_TITLE: Record<StrategyKind, string> = {
  paper: "Paper: simulated orders on the Paper account, no real money",
  live: "Live: real orders in your broker accounts",
  live_paper: "Live + Paper: real orders in your broker accounts and simulated orders on the Paper account",
  none: "No enabled account: link one before starting",
};

export function kindOf(value: StrategyKind | StrategyMode | string | null | undefined): StrategyKind {
  return value === "live" || value === "live_paper" || value === "none" ? value : "paper";
}

export function isLiveKind(kind: StrategyKind): boolean {
  return kind === "live" || kind === "live_paper";
}

export function ModeBadge({ mode, kind }: { mode?: StrategyMode | string; kind?: StrategyKind }) {
  const shown = kindOf(kind ?? mode);
  const live = isLiveKind(shown);
  return (
    <span className={live ? "mode-badge mode-badge-live" : "mode-badge mode-badge-paper"} title={KIND_TITLE[shown]}>
      {KIND_LABEL[shown]}
    </span>
  );
}

export const STRATEGY_STATE: Record<string, { tone: Tone; label: string }> = {
  starting: { tone: "info", label: "Starting" },
  running: { tone: "success", label: "Running" },
  waiting: { tone: "neutral", label: "Waiting for market" },
  stopping: { tone: "info", label: "Stopping" },
  stopped: { tone: "neutral", label: "Stopped" },
  finished: { tone: "neutral", label: "Finished for today" },
  crashed: { tone: "danger", label: "Crashed" },
};

export function strategyStateOf(state: string | null | undefined) {
  return (state && STRATEGY_STATE[state]) || { tone: "neutral" as Tone, label: state ? state : "Never started" };
}

export function StrategyStatePill({ state }: { state: string | null | undefined }) {
  const info = strategyStateOf(state);
  return <StatusPill tone={info.tone}>{info.label}</StatusPill>;
}

export function exactMoney(value: number, currency: string): string {
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  const symbol = currency === "USD" ? "$" : "₹";
  const digits = Math.abs(value).toLocaleString(currency === "USD" ? "en-US" : "en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  });
  return `${sign}${symbol}${digits}`;
}

export function Pnl({ value, currency = "INR" }: { value: number | null | undefined; currency?: Currency }) {
  const view = useDeltaView();
  if (value === null || value === undefined || !Number.isFinite(value)) return <span className="pnl">—</span>;
  const shown = shownPnl(value, currency, view);
  const amount = shown.value as number;
  const title = shown.converted
    ? `Exact: ${exactMoney(amount, "INR")} (${exactMoney(value, "USD")} at ₹${view.rate}/$)`
    : `Exact: ${exactMoney(value, currency)}`;
  return (
    <span className={pnlClass(amount)} title={title}>
      {formatMoney(amount, shown.currency)}
    </span>
  );
}

export function ServicesStrip({ focus = "both" }: { focus?: "both" | "legs" }) {
  const [services, setServices] = useState<StrategyServices | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  async function refresh() {
    try {
      setServices(await api<StrategyServices>("/strategies/services"));
      setFailure(null);
    } catch (error) {
      setFailure(toApiError(error, "Couldn't check the strategy services.").message);
    }
  }

  useEffect(() => {
    const timer = setTimeout(() => void refresh(), 0);
    return () => clearTimeout(timer);
  }, []);
  usePolling(() => void refresh(), 2000);

  if (failure) {
    return (
      <Notice tone="warning" title="Can't check the strategy services">
        {failure}
      </Notice>
    );
  }
  if (!services) return null;
  const strategyDown = focus === "both" && !services.strategy.reachable;
  const legsDown = !services.legs.reachable;
  if (!strategyDown && !legsDown) return null;
  const lastTick = msToIso(services.legs.last_tick_ms);
  return (
    <div className="services-strip">
      {legsDown && (
        <Notice tone="danger" title="The leg handler isn't running">
          Open legs aren&apos;t being watched: stop-losses, targets and trailing won&apos;t act, and manual leg actions
          can&apos;t be sent until it&apos;s back.
          {lastTick && <> Last tick it saw: {formatAgo(lastTick)}.</>}
        </Notice>
      )}
      {strategyDown && (
        <Notice tone="danger" title="The strategy service isn't running">
          Strategies can&apos;t start, stop or act on new candles. Open legs stay protected by the leg handler
          {legsDown ? " once it's back" : ""}.
        </Notice>
      )}
    </div>
  );
}
