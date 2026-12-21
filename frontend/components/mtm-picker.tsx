"use client";

import { useMemo, useRef, useState } from "react";

import { strategyPath, type RunOut, type StrategyOut } from "@/lib/api";
import {
  MAX_SERIES,
  dayLabel,
  priceKey,
  runLabel,
  specKey,
  type MtmSpec,
  type PnlCurrency,
  type PnlMode,
  type PnlScopes,
  type PnlSpan,
  type PriceSpec,
} from "@/lib/pnl";
import { useApi } from "@/lib/use-api";

import { Floating } from "./floating";
import { Segmented, useDismiss } from "./mtm-chart";

type Tab = "strategies" | "accounts" | "pairs" | "runs" | "price";

type UnderlyingRow = { name: string; segment: string; underlying_key: string | null };
type PriceOption = { spec: PriceSpec; group: string; detail: string };

const CRYPTO: PriceOption[] = [
  { spec: { kind: "key", key: "DELTA_INDEX:1", label: "BTC" }, group: "Crypto", detail: "Delta index .DEXBTUSD" },
  { spec: { kind: "key", key: "DELTA_INDEX:2", label: "ETH" }, group: "Crypto", detail: "Delta index .DEETHUSD" },
];

function priceOptions(
  indices: UnderlyingRow[],
  commodities: UnderlyingRow[],
  strategies: StrategyOut[],
  wanted: Set<number>,
): PriceOption[] {
  const byIndex = new Map<string, PriceSpec>();
  for (const row of indices) {
    if (row.underlying_key?.includes("_INDEX") && !byIndex.has(row.name))
      byIndex.set(row.name, { kind: "key", key: row.underlying_key, label: row.name });
  }
  const indexOptions = [...byIndex.values()]
    .sort((a, b) => a.label.localeCompare(b.label))
    .map((spec): PriceOption => ({ spec, group: "Indices", detail: spec.kind === "key" ? spec.key : "" }));
  const futures = [...new Set(commodities.map((row) => row.name))]
    .sort()
    .map(
      (name): PriceOption => ({
        spec: { kind: "future", underlying: name, segment: "MCX_FO", label: name },
        group: "Commodities",
        detail: "Near-month future",
      }),
    );
  const all = [...indexOptions, ...futures, ...CRYPTO];
  const known = new Map(all.map((option) => [option.spec.label, option]));
  const suggested: PriceOption[] = [];
  for (const strategy of strategies) {
    if (!wanted.has(strategy.id)) continue;
    const symbol = strategy.params.symbol.toUpperCase().replace(/USD$/, "");
    const found = known.get(symbol);
    const spec: PriceSpec = found
      ? found.spec
      : { kind: "future", underlying: symbol, segment: strategy.params.segment || "NSE_FO", label: symbol };
    if (suggested.some((option) => priceKey(option.spec) === priceKey(spec))) continue;
    suggested.push({ spec, group: "On this chart", detail: strategy.name });
  }
  return [...suggested, ...all.filter((option) => !suggested.some((item) => priceKey(item.spec) === priceKey(option.spec)))];
}

function Underlyings({
  chosen,
  onPick,
  strategyIds,
  query,
}: {
  chosen: PriceSpec | null;
  onPick: (spec: PriceSpec) => void;
  strategyIds: number[];
  query: string;
}) {
  const nse = useApi<{ results: UnderlyingRow[] }>("/instruments/underlyings?segment=NSE_FO&limit=1000");
  const bse = useApi<{ results: UnderlyingRow[] }>("/instruments/underlyings?segment=BSE_FO&limit=1000");
  const mcx = useApi<{ results: UnderlyingRow[] }>("/instruments/underlyings?segment=MCX_FO&limit=1000");
  const strategies = useApi<StrategyOut[]>(strategyIds.length ? "/strategies" : null);
  const options = useMemo(
    () =>
      priceOptions(
        [...(nse.data?.results ?? []), ...(bse.data?.results ?? [])],
        mcx.data?.results ?? [],
        strategies.data ?? [],
        new Set(strategyIds),
      ),
    [nse.data, bse.data, mcx.data, strategies.data, strategyIds],
  );
  const needle = query.trim().toUpperCase();
  const shown = needle ? options.filter((option) => option.spec.label.toUpperCase().includes(needle)) : options;
  const current = chosen ? priceKey(chosen) : null;
  if (shown.length === 0)
    return <p className="mtm-pick-empty">{nse.data || nse.error ? "No underlying matches." : "Loading…"}</p>;
  return (
    <ul className="mtm-pick-list">
      {shown.map((option, index) => {
        const key = priceKey(option.spec);
        const added = key === current;
        return (
          <li key={`${option.group}-${key}`}>
            {(index === 0 || shown[index - 1].group !== option.group) && (
              <span className="mtm-pick-group">{option.group}</span>
            )}
            <button
              type="button"
              className="mtm-pick-row"
              disabled={added}
              title={added ? "Already on the chart" : `Draw ${option.spec.label} on the right axis`}
              onClick={() => onPick(option.spec)}
            >
              <span className="mtm-pick-name">{option.spec.label}</span>
              <span className="mtm-pick-meta">{added ? "Added" : option.detail}</span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}
type Item = { spec: MtmSpec; label: string; meta: string };

function span(item: PnlSpan): string {
  return item.first_day === item.last_day
    ? dayLabel(item.first_day)
    : `${dayLabel(item.first_day)} – ${dayLabel(item.last_day)}`;
}

function Rows({
  items,
  chosen,
  full,
  onAdd,
  empty,
}: {
  items: Item[];
  chosen: Set<string>;
  full: boolean;
  onAdd: (spec: MtmSpec) => void;
  empty: string;
}) {
  if (items.length === 0) return <p className="mtm-pick-empty">{empty}</p>;
  return (
    <ul className="mtm-pick-list">
      {items.map((item) => {
        const key = specKey(item.spec);
        const added = chosen.has(key);
        return (
          <li key={key}>
            <button
              type="button"
              className="mtm-pick-row"
              disabled={added || full}
              title={added ? "Already on the chart" : full ? `Up to ${MAX_SERIES} series` : `Add ${item.label}`}
              onClick={() => onAdd(item.spec)}
            >
              <span className="mtm-pick-name">{item.label}</span>
              <span className="mtm-pick-meta">{added ? "Added" : item.meta}</span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

function Runs({
  strategies,
  chosen,
  full,
  onAdd,
  initial,
}: {
  strategies: { strategy_id: number; name: string }[];
  chosen: Set<string>;
  full: boolean;
  onAdd: (spec: MtmSpec) => void;
  initial: number | null;
}) {
  const [picked, setPicked] = useState<number | null>(initial);
  const strategyId = strategies.some((item) => item.strategy_id === picked)
    ? picked
    : (strategies[0]?.strategy_id ?? null);
  const runs = useApi<RunOut[]>(strategyId === null ? null : strategyPath(strategyId, "runs"));
  if (strategyId === null) return <p className="mtm-pick-empty">No strategy has P&amp;L yet.</p>;
  const items: Item[] = (runs.data ?? []).map((run) => {
    const mode: PnlMode = run.mode === "paper" ? "paper" : "live";
    return {
      spec: {
        kind: "run",
        strategyId,
        runId: run.run_id,
        mode,
        startedAt: run.started_at,
        endedAt: run.ended_at,
      },
      label: `${runLabel(run.started_at, run.ended_at)}${mode === "paper" ? " · paper" : ""}`,
      meta: run.run_id,
    };
  });
  return (
    <>
      <label className="mtm-pick-select">
        <span>Strategy</span>
        <select value={strategyId} onChange={(event) => setPicked(Number(event.target.value))}>
          {strategies.map((item) => (
            <option key={item.strategy_id} value={item.strategy_id}>
              {item.name}
            </option>
          ))}
        </select>
      </label>
      {runs.error ? (
        <p className="mtm-pick-empty">{runs.error.message}</p>
      ) : !runs.data ? (
        <p className="mtm-pick-empty">Loading runs…</p>
      ) : (
        <Rows items={items} chosen={chosen} full={full} onAdd={onAdd} empty="No runs of this strategy." />
      )}
    </>
  );
}

export function SeriesPicker({
  scopes,
  currency,
  chosen,
  onAdd,
  strategyHint,
  price,
  onPrice,
  priceAllowed,
  strategyIds,
}: {
  scopes: PnlScopes | undefined;
  currency: PnlCurrency;
  chosen: Set<string>;
  onAdd: (spec: MtmSpec) => void;
  strategyHint: number | null;
  price: PriceSpec | null;
  onPrice: (spec: PriceSpec) => void;
  priceAllowed: boolean;
  strategyIds: number[];
}) {
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<Tab>("strategies");
  const [query, setQuery] = useState("");
  const box = useRef<HTMLDivElement | null>(null);
  const button = useRef<HTMLButtonElement | null>(null);
  const panel = useRef<HTMLDivElement | null>(null);
  useDismiss(open, box, () => setOpen(false), panel);
  const full = chosen.size >= MAX_SERIES;

  const strategies = (scopes?.strategies ?? []).filter((item) => item.currencies.includes(currency));
  const accounts = (scopes?.accounts ?? []).filter((item) => item.currencies.includes(currency));
  const pairs = (scopes?.pairs ?? []).filter((item) => item.currency === currency);
  const names = new Map((scopes?.strategies ?? []).map((item) => [item.strategy_id, item.name]));
  const labels = new Map((scopes?.accounts ?? []).map((item) => [item.account_id, item.label]));
  const totals = (scopes?.modes.live ?? []).find((item) => item.currency === currency);

  const lists: Record<Exclude<Tab, "runs" | "price">, Item[]> = {
    strategies: strategies.map((item) => ({
      spec: { kind: "strategy", strategyId: item.strategy_id },
      label: `${item.name}${item.exists ? "" : " (deleted)"}`,
      meta: span(item),
    })),
    accounts: [
      ...(totals
        ? [
            {
              spec: { kind: "all" } as MtmSpec,
              label: "All live accounts",
              meta: span(totals),
            },
          ]
        : []),
      ...accounts.map((item) => ({
        spec: { kind: "account", accountId: item.account_id } as MtmSpec,
        label: item.label,
        meta: span(item),
      })),
    ],
    pairs: pairs.map((item) => ({
      spec: { kind: "pair", strategyId: item.strategy_id, accountId: item.account_id },
      label: `${names.get(item.strategy_id) ?? `Strategy ${item.strategy_id}`} · ${labels.get(item.account_id) ?? `Account ${item.account_id}`}`,
      meta: span(item),
    })),
  };
  const tabs: { id: Tab; label: string }[] = [
    { id: "strategies", label: "Strategies" },
    { id: "accounts", label: "Accounts" },
    { id: "pairs", label: "Strategy × account" },
    { id: "runs", label: "Runs" },
    ...(priceAllowed ? [{ id: "price" as Tab, label: "Underlying" }] : []),
  ];
  const current = tabs.some((item) => item.id === tab) ? tab : "strategies";
  const needle = query.trim().toLowerCase();
  const list = current === "runs" || current === "price" ? [] : lists[current];
  const searchable = current === "price" || (current !== "runs" && list.length > 8);
  const shown = needle && searchable ? list.filter((item) => item.label.toLowerCase().includes(needle)) : list;
  const canAdd = !full || priceAllowed;

  return (
    <div className="mtm-pick" ref={box}>
      <button
        ref={button}
        type="button"
        className="mtm-add"
        aria-expanded={open}
        disabled={!canAdd}
        title={canAdd ? "Add a strategy, account, run or underlying to compare" : `Up to ${MAX_SERIES} series`}
        onClick={() => setOpen((value) => !value)}
      >
        <span aria-hidden="true">+</span> Compare
      </button>
      {open && (
        <Floating anchor={button} panel={panel} placement="below-start">
          {(style) => (
            <div className="mc-pop mtm-pick-pop" role="dialog" aria-label="Add a series" ref={panel} style={style}>
              <div className="mtm-pick-tabs">
                <Segmented
                  label="Kind"
                  value={current}
                  options={tabs}
                  onChange={(next) => {
                    setTab(next);
                    setQuery("");
                  }}
                />
              </div>
              {current === "price" && (
                <p className="mtm-pick-note">Drawn as a dashed line on its own price axis, on the right.</p>
              )}
              {searchable && (
                <input
                  className="mtm-pick-search"
                  type="search"
                  placeholder={current === "price" ? "NIFTY, CRUDEOIL, BTC…" : "Filter"}
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  aria-label="Filter the list"
                />
              )}
              {current === "runs" ? (
                <Runs
                  strategies={strategies}
                  chosen={chosen}
                  full={full}
                  onAdd={onAdd}
                  initial={strategyHint}
                />
              ) : current === "price" ? (
                <Underlyings
                  chosen={price}
                  strategyIds={strategyIds}
                  query={query}
                  onPick={(spec) => {
                    onPrice(spec);
                    setOpen(false);
                  }}
                />
              ) : (
                <Rows
                  items={shown}
                  chosen={chosen}
                  full={full}
                  onAdd={onAdd}
                  empty={scopes ? "Nothing recorded yet." : "Loading…"}
                />
              )}
            </div>
          )}
        </Floating>
      )}
    </div>
  );
}
