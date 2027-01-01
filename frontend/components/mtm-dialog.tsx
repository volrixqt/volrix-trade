"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  Suspense,
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type MouseEvent,
  type ReactNode,
} from "react";

import { api, toApiError, type CountFrom } from "@/lib/api";
import { todayIst } from "@/lib/format";
import { formatMoney, usePnlView } from "@/lib/monitor";
import {
  INTERVALS,
  MAX_SERIES,
  MA_COLORS,
  RANGES,
  allowedIntervals,
  chartCurrencies,
  chartData,
  dayLabel,
  defaultSpecs,
  movingAverage,
  priceLine,
  pricePath,
  rangeQuery,
  rangeStart,
  runLabel,
  seriesPath,
  specKey,
  specMode,
  specTarget,
  strategyModes,
  type ChartLine,
  type MaKind,
  type MovingAverage,
  type MtmSpec,
  type PnlCurrency,
  type PnlInterval,
  type PnlMode,
  type PnlRange,
  type PnlScopes,
  type PnlSeries,
  type PriceSeries,
  type PriceSpec,
} from "@/lib/pnl";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";

import { ConnDialog } from "./conn-dialog";
import { useNow } from "./dashboard-kit";
import { useDeltaView } from "./funds";
import { PnlIcon } from "./icons";
import {
  IndicatorMenu,
  MtmPlot,
  Segmented,
  axisMoney,
  priceText,
  slotLabel,
  tone,
  type Average,
  type ChartType,
  type Hover,
} from "./mtm-chart";
import { SeriesPicker } from "./mtm-picker";

export type MtmOpen = { specs?: MtmSpec[]; mode?: PnlMode; currency?: PnlCurrency };

type View = { type: ChartType; range: PnlRange; interval: PnlInterval };
type Item = { spec: MtmSpec; color: number };
type Entry = { data?: PnlSeries; error?: string };
type Saved = { items: Item[] | null; price: PriceSpec | null };

const POLL_MS = 45_000;
const VIEW_KEY = "volrix.mtm-chart.view";
const MA_KEY = "volrix.mtm-chart.ma";
const SERIES_KEY = "volrix.mtm-chart.series";
const SAVED_ORIGINS = 40;
const STORE_EVENT = "volrix-mtm-chart";
const DEFAULT_VIEW: View = { type: "line", range: "1D", interval: "1m" };
const MAX_MAS = 5;
const COLLAPSED_CHIPS = 3;

const MtmContext = createContext<((open?: MtmOpen) => void) | null>(null);

function readStore(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStore(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value);
  } catch {}
  window.dispatchEvent(new Event(STORE_EVENT));
}

function subscribe(callback: () => void) {
  window.addEventListener(STORE_EVENT, callback);
  window.addEventListener("storage", callback);
  return () => {
    window.removeEventListener(STORE_EVENT, callback);
    window.removeEventListener("storage", callback);
  };
}

function useStored(key: string): string | null {
  return useSyncExternalStore(
    subscribe,
    () => readStore(key),
    () => null,
  );
}

function parseView(raw: string | null): View {
  try {
    const value = raw ? (JSON.parse(raw) as Partial<View>) : {};
    const range = RANGES.some((item) => item.id === value.range) ? (value.range as PnlRange) : DEFAULT_VIEW.range;
    const interval = INTERVALS.some((item) => item.id === value.interval)
      ? (value.interval as PnlInterval)
      : (RANGES.find((item) => item.id === range)?.fallback ?? "1m");
    return { type: value.type === "candles" ? "candles" : "line", range, interval };
  } catch {
    return DEFAULT_VIEW;
  }
}

function parseMas(raw: string | null): MovingAverage[] {
  try {
    const value = raw ? (JSON.parse(raw) as MovingAverage[]) : [];
    return Array.isArray(value)
      ? value
          .filter((ma) => (ma.kind === "SMA" || ma.kind === "EMA") && Number.isInteger(ma.period) && ma.period > 0)
          .slice(0, MAX_MAS)
      : [];
  } catch {
    return [];
  }
}

function originKey(initial: MtmOpen, scopes: PnlScopes | undefined): string | null {
  if (!initial.specs?.length && !scopes) return null;
  return openingSpecs(initial, scopes).map(specKey).join(",");
}

function readSavedAll(): Record<string, Saved> {
  try {
    const value = JSON.parse(readStore(SERIES_KEY) ?? "{}") as unknown;
    return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, Saved>) : {};
  } catch {
    return {};
  }
}

function readSaved(origin: string): Saved | null {
  const entry = readSavedAll()[origin];
  if (!entry || typeof entry !== "object") return null;
  const items = Array.isArray(entry.items)
    ? entry.items
        .filter((item) => item && typeof item === "object" && item.spec && Number.isInteger(item.color))
        .slice(0, MAX_SERIES)
    : null;
  const price = entry.price && (entry.price.kind === "key" || entry.price.kind === "future") ? entry.price : null;
  if (!items?.length && !price) return null;
  return { items: items?.length ? items : null, price };
}

function writeSaved(origin: string, saved: Saved | null) {
  const all = readSavedAll();
  delete all[origin];
  if (saved) all[origin] = saved;
  const kept = Object.fromEntries(Object.entries(all).slice(-SAVED_ORIGINS));
  try {
    window.localStorage.setItem(SERIES_KEY, JSON.stringify(kept));
  } catch {}
}

function knownSpec(spec: MtmSpec, scopes: PnlScopes): boolean {
  const strategy = (id: number) => scopes.strategies.some((item) => item.strategy_id === id);
  switch (spec.kind) {
    case "all":
      return true;
    case "strategy":
    case "run":
      return strategy(spec.strategyId);
    case "account":
      return scopes.accounts.some((item) => item.account_id === spec.accountId);
    case "pair":
      return scopes.pairs.some((item) => item.strategy_id === spec.strategyId && item.account_id === spec.accountId);
    default:
      return false;
  }
}

function useSeriesMany(requests: { key: string; path: string }[]) {
  const [store, setStore] = useState<Record<string, Entry>>({});
  const [latest, setLatest] = useState<Record<string, string>>({});
  const requested = useRef(new Set<string>());
  const mounted = useRef(true);
  const signature = requests.map((request) => `${request.key} ${request.path}`).join("\n");

  const load = useCallback((key: string, path: string) => {
    api<PnlSeries>(path).then(
      (data) => {
        if (!mounted.current) return;
        setStore((current) => ({ ...current, [path]: { data } }));
        setLatest((current) => (current[key] === path ? current : { ...current, [key]: path }));
      },
      (error: unknown) =>
        mounted.current &&
        setStore((current) => ({ ...current, [path]: { ...current[path], error: toApiError(error).message } })),
    );
  }, []);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    for (const line of signature.split("\n")) {
      const [key, path] = line.split(" ");
      if (!path || requested.current.has(path)) continue;
      requested.current.add(path);
      load(key, path);
    }
  }, [signature, load]);

  const live = requests.some(({ path }) => {
    const data = store[path]?.data;
    return data !== undefined && data.to >= data.today;
  });
  const refresh = useCallback(() => {
    for (const line of signature.split("\n")) {
      const [key, path] = line.split(" ");
      const data = store[path]?.data;
      if (data && data.to >= data.today) load(key, path);
    }
  }, [signature, store, load]);
  usePolling(refresh, live ? POLL_MS : null);

  return { store, latest, live };
}

function useChartData(
  items: Item[],
  pathKey: string,
  store: Record<string, Entry>,
  latest: Record<string, string>,
  scopes: PnlScopes | undefined,
  currency: PnlCurrency,
  interval: PnlInterval,
  countFrom: CountFrom,
  elapsed: boolean,
) {
  return useMemo(() => {
    const keys = pathKey.split("|");
    const runsOf = new Set(items.flatMap((item) => (item.spec.kind === "run" ? [item.spec.strategyId] : [])));
    const shown: Shown = {
      runs: runsOf,
      strategies: new Set(items.flatMap((item) => (item.spec.kind === "strategy" ? [item.spec.strategyId] : []))),
      accounts: new Set(items.flatMap((item) => (item.spec.kind === "account" ? [item.spec.accountId] : []))),
    };
    const shownData = items.map((item, index) => {
      const previous = store[latest[specKey(item.spec)]]?.data;
      const same =
        previous?.currency === currency && (item.spec.kind === "run" || previous.count_from === countFrom);
      return store[keys[index]]?.data ?? (same ? previous : undefined);
    });
    const inputs = items.map((item, index) => ({
      key: specKey(item.spec),
      color: item.color,
      label: specLabel(item.spec, scopes, shown),
      bars: shownData[index]?.bars ?? [],
    }));
    return { shownData, inputs, data: chartData(inputs, interval, elapsed) };
  }, [items, pathKey, store, latest, scopes, currency, interval, countFrom, elapsed]);
}

type Shown = { runs: Set<number>; strategies: Set<number>; accounts: Set<number> };

function specLabel(spec: MtmSpec, scopes: PnlScopes | undefined, shown: Shown): string {
  const strategy = (id: number) => scopes?.strategies.find((item) => item.strategy_id === id)?.name ?? `Strategy ${id}`;
  const account = (id: number) => scopes?.accounts.find((item) => item.account_id === id)?.label ?? `Account ${id}`;
  switch (spec.kind) {
    case "all":
      return "All live accounts";
    case "strategy":
      return strategyModes(scopes, spec.strategyId).length > 1
        ? `${strategy(spec.strategyId)} · live accounts`
        : strategy(spec.strategyId);
    case "account":
      return account(spec.accountId);
    case "pair":
      if (shown.strategies.has(spec.strategyId) && !shown.accounts.has(spec.accountId)) return account(spec.accountId);
      if (shown.accounts.has(spec.accountId) && !shown.strategies.has(spec.strategyId))
        return strategy(spec.strategyId);
      return `${strategy(spec.strategyId)} · ${account(spec.accountId)}`;
    case "run":
      return shown.runs.size > 1
        ? `${strategy(spec.strategyId)} · ${runLabel(spec.startedAt, spec.endedAt)}`
        : runLabel(spec.startedAt, spec.endedAt);
  }
}

function nextColor(items: Item[]): number {
  const used = new Set(items.map((item) => item.color));
  return Array.from({ length: MAX_SERIES }, (_, index) => index).find((index) => !used.has(index)) ?? 0;
}

function quietText(range: PnlRange): string {
  return range === "1D" ? "No P&L today" : "No P&L in this range";
}

function lineSummary(line: ChartLine | undefined, currency: string, range: PnlRange): string {
  if (!line || line.last < 0) return quietText(range);
  const parts = [
    `Last ${formatMoney(line.values[line.last] as number, currency)}`,
    `High ${formatMoney(line.values[line.high] as number, currency)}`,
    `Low ${formatMoney(line.values[line.low] as number, currency)}`,
  ];
  if (line.drawdown) parts.push(`Max drawdown ${formatMoney(-line.drawdown.amount, currency)}`);
  return parts.join(" · ");
}

function openingSpecs(initial: MtmOpen, scopes: PnlScopes | undefined): MtmSpec[] {
  if (initial.specs?.length) return initial.specs.slice(0, MAX_SERIES);
  const paper = (scopes?.accounts ?? []).filter((account) => account.mode === "paper");
  if (initial.mode === "paper" && paper.length > 0) {
    return paper.slice(0, MAX_SERIES).map((account): MtmSpec => ({ kind: "account", accountId: account.account_id }));
  }
  return [{ kind: "all" }];
}

function useDefaultItems(
  initial: MtmOpen,
  scopes: PnlScopes | undefined,
  currency: PnlCurrency,
  since: string | null,
) {
  return useMemo<Item[]>(() => {
    const specs = openingSpecs(initial, scopes);
    const origin = specs.length === 1 ? specs[0] : null;
    const expanded =
      scopes && origin && (origin.kind === "all" || origin.kind === "strategy" || origin.kind === "account")
        ? defaultSpecs(origin, scopes, currency, since)
        : specs;
    return expanded.map((spec, color) => ({ spec, color }));
  }, [initial, scopes, currency, since]);
}

function usePrice(path: string | null, live: boolean) {
  const [state, setState] = useState<{ path: string; data?: PriceSeries; error?: string } | null>(null);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    if (!path) return;
    let active = true;
    api<PriceSeries>(path).then(
      (data) => active && setState({ path, data }),
      (error: unknown) =>
        active && setState((current) => ({ path, data: current?.path === path ? current.data : undefined, error: toApiError(error).message })),
    );
    return () => {
      active = false;
    };
  }, [path, version]);
  const reload = useCallback(() => setVersion((value) => value + 1), []);
  usePolling(reload, path && live ? POLL_MS : null);
  return state && state.path === path ? state : null;
}

function MtmDialog({ initial, onClose }: { initial: MtmOpen; onClose: () => void }) {
  const scopes = useApi<PnlScopes>("/pnl/scopes");
  const delta = useDeltaView();
  const initialCurrency = initial.currency === "USD" && delta.inr ? "INR" : initial.currency;
  const [askedCurrency, setCurrency] = useState<PnlCurrency | undefined>(initialCurrency);
  const origin = useMemo(() => originKey(initial, scopes.data), [initial, scopes.data]);
  const [cleared, setCleared] = useState(false);
  const saved = useMemo(() => (origin && !cleared ? readSaved(origin) : null), [origin, cleared]);
  const [touched, setTouched] = useState(false);
  const [picked, setItems] = useState<Item[] | null>(null);
  const [priceChoice, setPriceChoice] = useState<PriceSpec | null | undefined>(undefined);
  const price = priceChoice === undefined ? (saved?.price ?? null) : priceChoice;
  const [allChips, setAllChips] = useState(false);
  const [focusKey, setFocus] = useState<string | null>(null);
  const [hover, setHover] = useState<Hover | null>(null);
  const view = parseView(useStored(VIEW_KEY));
  const storedMas = useStored(MA_KEY);
  const mas = useMemo(() => parseMas(storedMas), [storedMas]);
  const now = useNow(30_000);
  const [countFrom, swapCountFrom] = usePnlView();

  const remembered = useMemo(() => {
    const known = scopes.data;
    if (!saved?.items) return null;
    if (!known) return saved.items;
    const kept = saved.items.filter((item) => knownSpec(item.spec, known));
    return kept.length > 0 ? kept : null;
  }, [saved, scopes.data]);
  const selection = picked ?? remembered;
  const today = todayIst();
  const since = rangeStart(view.range, today, scopes.data);
  const specs = selection?.map((item) => item.spec) ?? openingSpecs(initial, scopes.data);
  const available = chartCurrencies(specs, scopes.data, since);
  const currency = askedCurrency && available.includes(askedCurrency)
    ? askedCurrency
    : (available[0] ?? initialCurrency ?? "INR");
  const defaults = useDefaultItems(initial, scopes.data, currency, since);
  const items = selection ?? defaults;
  const allRuns = items.every((item) => item.spec.kind === "run");
  const elapsed = allRuns && items.length > 1;
  const allowed = allRuns ? INTERVALS.map((item) => item.id) : allowedIntervals(view.range);
  const interval = allowed.includes(view.interval)
    ? view.interval
    : (RANGES.find((item) => item.id === view.range)?.fallback ?? allowed[0]);
  const canShowCandles = items.length === 1;
  const type: ChartType = canShowCandles ? view.type : "line";
  const paths = items.map((item) =>
    seriesPath(
      specTarget(item.spec, scopes.data, currency),
      interval,
      item.spec.kind === "run" ? "entry" : countFrom,
      item.spec.kind === "run" ? {} : rangeQuery(view.range, today),
    ),
  );
  const { store, latest, live } = useSeriesMany(
    items.map((item, index) => ({ key: specKey(item.spec), path: paths[index] })),
  );
  const { shownData, inputs, data } = useChartData(
    items,
    paths.join("|"),
    store,
    latest,
    scopes.data,
    currency,
    interval,
    countFrom,
    elapsed,
  );
  const focus = items.some((item) => specKey(item.spec) === focusKey) ? focusKey : specKey(items[0].spec);
  const focusedIndex = items.findIndex((item) => specKey(item.spec) === focus);
  const focusedLine = data.lines.find((line) => line.key === focus);
  const focusedData = shownData[focusedIndex];
  const focusedPaper = focusedIndex >= 0 && specMode(items[focusedIndex].spec, scopes.data) === "paper";

  const averages = useMemo<Average[]>(() => {
    if (!focusedLine || mas.length === 0) return [];
    const own: number[] = [];
    const positions: number[] = [];
    focusedLine.points.forEach((point, index) => {
      if (point && point !== focusedLine.points[index - 1]) {
        own.push(point.close);
        positions.push(index);
      }
    });
    return mas.map((ma) => {
      const values: (number | null)[] = new Array(data.length).fill(null);
      movingAverage(own, ma.kind, ma.period).forEach((value, at) => {
        values[positions[at]] = value;
      });
      return { ma, values };
    });
  }, [focusedLine, mas, data.length]);

  const priceAllowed = !elapsed;
  const shownPrice = priceAllowed ? price : null;
  const priceData = usePrice(
    shownPrice && data.length ? pricePath(shownPrice, interval, data.days[0], data.days[data.length - 1]) : null,
    live,
  );
  const priceBars = priceData?.data?.bars;
  const line = shownPrice && priceBars && data.length ? priceLine(data, priceBars, interval, shownPrice.label) : null;

  const shownHover = hover && hover.index < data.length ? hover : null;
  const point = focusedLine
    ? shownHover
      ? focusedLine.points[shownHover.index]
      : focusedLine.last >= 0
        ? focusedLine.points[focusedLine.last]
        : null
    : null;
  const fresh = Boolean(live && focusedData?.last && now - Date.parse(focusedData.last.at) < 15 * 60_000);
  const loading = items.some((_, index) => !store[paths[index]]);
  const empty = !loading && data.lines.every((line) => line.last < 0);
  const errors = items.map((_, index) => store[paths[index]]?.error);
  const quiet = quietText(allRuns ? "All" : view.range);
  const idle = items.filter((item, index) => {
    const line = data.lines.find((entry) => entry.key === specKey(item.spec));
    return store[paths[index]]?.data !== undefined && (!line || line.last < 0);
  });

  function setView(next: Partial<View>) {
    const merged = { ...view, interval, ...next };
    if (next.range && !next.interval) merged.interval = RANGES.find((item) => item.id === next.range)?.fallback ?? "1m";
    setHover(null);
    writeStore(VIEW_KEY, JSON.stringify(merged));
  }

  function addMa(kind: MaKind, period: number) {
    if (mas.some((ma) => ma.kind === kind && ma.period === period)) return;
    const used = new Set(mas.map((ma) => ma.color));
    const color = Array.from({ length: MA_COLORS }, (_, index) => index).find((index) => !used.has(index)) ?? 0;
    writeStore(
      MA_KEY,
      JSON.stringify([...mas, { id: `${kind}${period}-${Date.now().toString(36)}`, kind, period, color }]),
    );
  }

  useEffect(() => {
    if (touched && origin) writeSaved(origin, { items: picked ?? saved?.items ?? null, price });
  }, [touched, origin, picked, saved, price]);

  function setPrice(next: PriceSpec | null) {
    setPriceChoice(next);
    setTouched(true);
  }

  function reset() {
    if (origin) writeSaved(origin, null);
    setCleared(true);
    setTouched(false);
    setItems(null);
    setPriceChoice(null);
    setFocus(null);
    setHover(null);
  }

  function add(spec: MtmSpec) {
    const key = specKey(spec);
    setTouched(true);
    setItems((current) => {
      const base = current ?? remembered ?? defaults;
      return base.some((item) => specKey(item.spec) === key) || base.length >= MAX_SERIES
        ? base
        : [...base, { spec, color: nextColor(base) }];
    });
    setFocus(key);
  }

  function remove(keys: string[]) {
    setTouched(true);
    setItems((current) => {
      const base = current ?? remembered ?? defaults;
      const kept = base.filter((item) => !keys.includes(specKey(item.spec)));
      return kept.length > 0 ? kept : base.slice(0, 1);
    });
    setHover(null);
  }

  const rangeText =
    data.length === 0
      ? ""
      : elapsed
        ? "Runs lined up from their start"
        : interval === "1d" || data.days[0] !== data.days[data.length - 1]
          ? countFrom === "today" && !allRuns && point
            ? `On ${dayLabel(point.day, "long")}`
            : `${dayLabel(data.days[0])} – ${dayLabel(data.days[data.length - 1])}`
          : data.days[0] === today
            ? "Today"
            : dayLabel(data.days[0], "long");
  const strategyHint =
    items
      .map((item) => item.spec)
      .find((spec) => spec.kind === "strategy" || spec.kind === "run" || spec.kind === "pair") ?? null;
  const strategyIds = [
    ...new Set(items.flatMap((item) => ("strategyId" in item.spec ? [item.spec.strategyId] : []))),
  ];

  return (
    <ConnDialog label="MTM chart" onClose={onClose} size="xl">
      <div className="mtm">
        <header className="mtm-head">
          <h2 className="mtm-title">
            <PnlIcon size={16} />
            MTM
          </h2>
          <div className="mtm-tools">
            {available.length > 1 && (
              <Segmented
                label="Currency"
                value={currency}
                options={available.map((item) => ({ id: item, label: item === "INR" ? "₹" : "$" }))}
                onChange={(next) => setCurrency(next)}
              />
            )}
            {allRuns ? (
              <span className="mtm-note" title="Each run is shown from its start to its stop">
                Run windows
              </span>
            ) : (
              <>
                <Segmented
                  label="Count P&L from"
                  value={countFrom}
                  options={[
                    { id: "today", label: view.range === "1D" ? "P&L today" : "P&L by day" },
                    { id: "entry", label: "From entry" },
                  ]}
                  onChange={(next) => next !== countFrom && swapCountFrom()}
                />
                <Segmented
                  label="Range"
                  value={view.range}
                  options={RANGES.map((item) => ({ id: item.id, label: item.label }))}
                  onChange={(range) => setView({ range })}
                />
              </>
            )}
            <label className="mtm-select" title="Bar interval">
              <span className="visually-hidden">Interval</span>
              <select value={interval} onChange={(event) => setView({ interval: event.target.value as PnlInterval })}>
                {INTERVALS.map((item) => (
                  <option key={item.id} value={item.id} disabled={!allowed.includes(item.id)}>
                    {item.label}
                  </option>
                ))}
              </select>
            </label>
            {canShowCandles && (
              <Segmented
                label="Chart type"
                value={type}
                options={[
                  { id: "line", label: "Line" },
                  { id: "candles", label: "Candles" },
                ]}
                onChange={(next) => setView({ type: next })}
              />
            )}
          </div>
        </header>

        <div className="mtm-series" data-all={allChips || undefined}>
          {items.map((item, index) => {
            const key = specKey(item.spec);
            const line = data.lines.find((entry) => entry.key === key);
            const value = line && line.last >= 0 ? line.values[line.last] : null;
            const error = errors[index];
            const waiting = !store[paths[index]];
            const label = inputs[index].label;
            const silent = !error && !waiting && (!line || line.last < 0);
            return (
              <span
                key={key}
                className="mtm-chip"
                data-focus={key === focus || undefined}
                data-color={item.color}
                data-extra={(index >= COLLAPSED_CHIPS && key !== focus) || undefined}
                data-idle={silent || undefined}
              >
                <button
                  type="button"
                  className="mtm-chip-main"
                  aria-pressed={key === focus}
                  title={`${label}\n${error ?? lineSummary(line, currency, allRuns ? "All" : view.range)}${items.length > 1 ? "\nClick to focus: high, low and drawdown" : ""}`}
                  onClick={() => setFocus(key)}
                >
                  <span
                    className="mc-dot"
                    data-color={item.color}
                    data-state={error ? "error" : waiting ? "loading" : undefined}
                    aria-hidden="true"
                  />
                  <span className="mtm-chip-name">{label}</span>
                  <span
                    className="mtm-chip-value"
                    data-tone={value === null || value === undefined ? undefined : tone(value)}
                  >
                    {error
                      ? "!"
                      : silent
                        ? quiet
                        : value === null || value === undefined
                          ? "—"
                          : axisMoney(value, currency)}
                  </span>
                </button>
                {items.length > 1 && (
                  <button
                    type="button"
                    className="mtm-chip-x"
                    aria-label={`Remove ${label}`}
                    title="Remove from the chart"
                    onClick={() => remove([key])}
                  >
                    ×
                  </button>
                )}
              </span>
            );
          })}
          {items.length > COLLAPSED_CHIPS && (
            <button
              type="button"
              className="mtm-more"
              aria-expanded={allChips}
              onClick={() => setAllChips((value) => !value)}
            >
              {allChips ? "Fewer" : `+${items.length - COLLAPSED_CHIPS} more`}
            </button>
          )}
          {items.length > 1 && idle.length > 0 && idle.length < items.length && (
            <button
              type="button"
              className="mtm-prune"
              title={idle.map((item) => inputs[items.indexOf(item)].label).join("\n")}
              onClick={() => remove(idle.map((item) => specKey(item.spec)))}
            >
              Remove {idle.length === 1 ? "1 series" : `${idle.length} series`} without P&amp;L
            </button>
          )}
          {shownPrice && (
            <span className="mtm-chip mtm-chip-price" title={`${shownPrice.label}: price on the right axis, in its own units`}>
              <span className="mtm-chip-main" data-static="">
                <span className="mc-key mc-key-price" aria-hidden="true" />
                <span className="mtm-chip-name">{shownPrice.label}</span>
                <span className="mtm-chip-axis">right axis</span>
                <span className="mtm-chip-value">
                  {priceData?.error && !line
                    ? "!"
                    : line && line.last >= 0
                      ? priceText(line.values[line.last] as number)
                      : "—"}
                </span>
              </span>
              <button
                type="button"
                className="mtm-chip-x"
                aria-label={`Remove ${shownPrice.label}`}
                onClick={() => setPrice(null)}
              >
                ×
              </button>
            </span>
          )}
          <SeriesPicker
            scopes={scopes.data}
            currency={currency}
            chosen={new Set(items.map((item) => specKey(item.spec)))}
            onAdd={add}
            strategyHint={strategyHint && "strategyId" in strategyHint ? strategyHint.strategyId : null}
            price={shownPrice}
            onPrice={setPrice}
            priceAllowed={priceAllowed}
            strategyIds={strategyIds}
          />
          {(touched || saved) && (
            <button
              type="button"
              className="mtm-reset"
              title="The chart remembers the series you add or remove each time it is opened from here. Reset goes back to the default series."
              onClick={reset}
            >
              Reset
            </button>
          )}
          <span className="mtm-mas" role="group" aria-label="Moving averages">
            {mas.length > 0 && <span className="mtm-mas-tag">MA</span>}
            {mas.map((ma) => (
              <span key={ma.id} className="mtm-ma">
                <span className="mc-key" data-color={ma.color} aria-hidden="true" />
                {ma.kind} {ma.period}
                <button
                  type="button"
                  aria-label={`Remove ${ma.kind} ${ma.period}`}
                  onClick={() => writeStore(MA_KEY, JSON.stringify(mas.filter((item) => item.id !== ma.id)))}
                >
                  ×
                </button>
              </span>
            ))}
            <IndicatorMenu onAdd={addMa} full={mas.length >= MAX_MAS} max={MAX_MAS} compact={mas.length > 0} />
          </span>
        </div>

        <section className="mc" aria-label="MTM chart">
          <div className="mc-head">
            <div className="mc-figure">
              <span className="mc-title">
                {items.length > 1 && focusedLine && (
                  <span className="mc-dot" data-color={focusedLine.color} aria-hidden="true" />
                )}
                {focusedLine?.label ?? "MTM"}
                {focusedPaper && <span className="mc-paper">Paper</span>}
                {fresh && (
                  <span className="mc-live" title="Refreshes every 45 seconds">
                    <span className="mc-live-dot" aria-hidden="true" />
                    Updating
                  </span>
                )}
              </span>
              <span className="mc-big" data-tone={point ? tone(point.close) : "flat"}>
                {point ? formatMoney(point.close, currency) : "—"}
              </span>
              <span className="mc-sub">
                {shownHover && point ? slotLabel(data, shownHover.index, interval, true) : rangeText}
              </span>
            </div>
            <dl className="mc-stats">
              <div>
                <dt>Booked</dt>
                <dd data-tone={point ? tone(point.booked) : "flat"}>
                  {point ? formatMoney(point.booked, currency) : "—"}
                </dd>
              </div>
              <div>
                <dt>Open</dt>
                <dd data-tone={point ? tone(point.open_pnl) : "flat"}>
                  {point ? formatMoney(point.open_pnl, currency) : "—"}
                </dd>
              </div>
              <div title="Highest close in the range">
                <dt>High</dt>
                <dd
                  data-tone={
                    focusedLine && focusedLine.high >= 0 ? tone(focusedLine.values[focusedLine.high] as number) : "flat"
                  }
                >
                  {focusedLine && focusedLine.high >= 0
                    ? formatMoney(focusedLine.values[focusedLine.high] as number, currency)
                    : "—"}
                </dd>
              </div>
              <div title="Lowest close in the range">
                <dt>Low</dt>
                <dd
                  data-tone={
                    focusedLine && focusedLine.low >= 0 ? tone(focusedLine.values[focusedLine.low] as number) : "flat"
                  }
                >
                  {focusedLine && focusedLine.low >= 0
                    ? formatMoney(focusedLine.values[focusedLine.low] as number, currency)
                    : "—"}
                </dd>
              </div>
              <div title="The largest fall from a high within one day, shaded on the chart">
                <dt>
                  <span className="mc-dt-full">Max drawdown</span>
                  <span className="mc-dt-short">Max DD</span>
                </dt>
                <dd data-tone={focusedLine?.drawdown ? "down" : "flat"}>
                  {focusedLine?.drawdown ? formatMoney(-focusedLine.drawdown.amount, currency) : "—"}
                </dd>
              </div>
            </dl>
          </div>

          <div className="mtm-stage" data-loading={loading || undefined}>
            {data.length > 0 && (
              <MtmPlot
                data={data}
                focus={focus}
                type={type}
                interval={interval}
                currency={currency}
                averages={averages}
                live={fresh}
                height={420}
                hover={shownHover}
                onHover={setHover}
                animate={`${countFrom}|${interval}|${view.range}|${type}|${items.length}`}
                price={line}
              />
            )}
            {empty && (
              <div className="mc-empty">
                <strong>{quiet}</strong>
                <span>
                  A point is stored every minute while a strategy holds a position, and whenever its P&amp;L changes.
                </span>
              </div>
            )}
            {!empty && errors.every(Boolean) && (
              <div className="mc-empty" data-tone="danger">
                <strong>Can&apos;t load the chart</strong>
                <span>{errors[0]}</span>
              </div>
            )}
            {data.length === 0 && loading && <div className="mc-skeleton" aria-hidden="true" />}
          </div>
        </section>
      </div>
    </ConnDialog>
  );
}

function FromUrl({ open }: { open: (value?: MtmOpen) => void }) {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const asked = params.get("mtm");
  useEffect(() => {
    if (asked === null) return;
    open(asked === "paper" || asked === "live" ? { mode: asked } : {});
    const rest = new URLSearchParams(params.toString());
    rest.delete("mtm");
    const query = rest.toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  }, [asked, open, params, pathname, router]);
  return null;
}

export function MtmProvider({ enabled, children }: { enabled: boolean; children: ReactNode }) {
  const [state, setState] = useState<{ open: MtmOpen; id: number } | null>(null);
  const open = useCallback(
    (value: MtmOpen = {}) => setState((current) => ({ open: value, id: (current?.id ?? 0) + 1 })),
    [],
  );
  return (
    <MtmContext.Provider value={open}>
      {children}
      {enabled && state && <MtmDialog key={state.id} initial={state.open} onClose={() => setState(null)} />}
      {enabled && (
        <Suspense fallback={null}>
          <FromUrl open={open} />
        </Suspense>
      )}
    </MtmContext.Provider>
  );
}

export function useMtm(): (open?: MtmOpen) => void {
  return useContext(MtmContext) ?? (() => undefined);
}

export function MtmButton({
  open,
  label,
  className,
  children,
}: {
  open: MtmOpen;
  label: string;
  className?: string;
  children?: ReactNode;
}) {
  const show = useMtm();
  return (
    <button
      type="button"
      className={className ?? "mtm-open"}
      title={label}
      aria-label={children ? undefined : label}
      onClick={(event: MouseEvent<HTMLButtonElement>) => {
        event.stopPropagation();
        show(open);
      }}
    >
      {children ?? <PnlIcon size={14} />}
    </button>
  );
}
