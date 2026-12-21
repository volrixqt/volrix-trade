"use client";

import Link from "next/link";
import { useState } from "react";

import { legsPath, type LegOut, type LegRow, type LegStatusFilter, type StrategyOut } from "@/lib/api";
import { formatDate, todayIst } from "@/lib/format";
import { useMonitor } from "@/lib/monitor";
import { usePolling } from "@/lib/use-polling";

import { Segmented } from "./compact-ui";
import { LegStats, LegTable, useLegList, useLiveLegs } from "./leg-table";
import { Notice, Skeleton } from "./ui";

const FALLBACK_POLL_MS = 2_000;

const VIEWS: { value: LegStatusFilter; label: string }[] = [
  { value: "open", label: "Open" },
  { value: "closed", label: "Closed" },
  { value: "all", label: "All" },
];

export type LegFilter = { status: LegStatusFilter; date: string; strategyId: string };

function emptyText(filter: LegFilter): string {
  const day = filter.date === todayIst() ? "today" : `on ${formatDate(filter.date)}`;
  if (filter.status === "open") return "No open legs.";
  if (filter.status === "closed") return `No legs closed ${day}.`;
  return `No legs ${day}.`;
}

function pick(legs: LegRow[], filter: LegFilter): LegRow[] {
  return legs.filter((leg) => {
    if (filter.strategyId && leg.strategy_id !== filter.strategyId) return false;
    if (filter.status === "open") return !leg.final;
    if (filter.status === "closed") return leg.final;
    return true;
  });
}

export function LegsView({
  strategyId,
  strategies,
  initialStatus = "open",
}: {
  strategyId?: number;
  strategies?: StrategyOut[];
  initialStatus?: LegStatusFilter;
}) {
  const today = todayIst();
  const [filter, setFilterState] = useState<LegFilter>(() => ({
    status: initialStatus,
    date: today,
    strategyId: strategyId !== undefined ? String(strategyId) : "",
  }));
  const setFilter = (changes: Partial<LegFilter>) => setFilterState((current) => ({ ...current, ...changes }));
  const monitor = useMonitor();
  const live = useLiveLegs();
  const pushed = live !== null && (filter.status === "open" || filter.date === today);
  const path = pushed
    ? null
    : legsPath({
        status: filter.status,
        strategy_id: filter.strategyId || undefined,
        date: filter.status === "open" ? undefined : filter.date,
      });
  const fetched = useLegList(path);
  usePolling(fetched.reload, path !== null && live === null ? FALLBACK_POLL_MS : null);
  const legs: LegRow[] | undefined = pushed ? pick(live ?? [], filter) : fetched.data?.legs;
  const showStrategy = !filter.strategyId;

  function changed(leg?: LegOut) {
    if (leg) monitor.refresh();
    if (path !== null) fetched.reload();
  }

  return (
    <div className="legs-view">
      <div className="legs-bar" role="search" aria-label="Filter legs">
        <Segmented
          label="Legs"
          value={filter.status}
          options={VIEWS}
          onChange={(status) => setFilter({ status })}
        />
        {filter.status !== "open" && (
          <input
            type="date"
            className="legs-date"
            aria-label="Day"
            value={filter.date}
            max={today}
            onChange={(event) => setFilter({ date: event.target.value || today })}
          />
        )}
        {strategies && strategies.length > 0 && strategyId === undefined && (
          <select
            className="legs-select"
            aria-label="Strategy"
            value={filter.strategyId}
            onChange={(event) => setFilter({ strategyId: event.target.value })}
          >
            <option value="">All strategies</option>
            {strategies.map((strategy) => (
              <option key={strategy.id} value={String(strategy.id)}>
                {strategy.name}
              </option>
            ))}
          </select>
        )}
        {legs && legs.length > 0 && <LegStats legs={legs} closedOnly={filter.status === "closed"} />}
        {strategyId !== undefined && (
          <Link href="/positions" className="legs-link">
            Broker positions →
          </Link>
        )}
      </div>
      {fetched.error && !pushed && <Notice tone="danger">{fetched.error.message}</Notice>}
      {!legs && !fetched.error && <Skeleton lines={3} />}
      {legs && legs.length === 0 && <p className="legs-empty">{emptyText(filter)}</p>}
      {legs && legs.length > 0 && <LegTable legs={legs} showStrategy={showStrategy} onChanged={changed} sortId="positions-legs" />}
    </div>
  );
}
