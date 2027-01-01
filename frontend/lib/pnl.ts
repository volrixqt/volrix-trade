import type { CountFrom } from "./api";

export type PnlScope = "all" | "account" | "strategy" | "strategy_account";
export type PnlMode = "live" | "paper";
export type PnlCurrency = "INR" | "USD";
export type PnlInterval = "1m" | "3m" | "5m" | "15m" | "30m" | "1h" | "1d";
export type PnlRange = "1D" | "5D" | "1M" | "3M" | "All";

export type PnlBar = {
  at: string;
  day: string;
  open: number;
  high: number;
  low: number;
  close: number;
  booked: number;
  open_pnl: number;
  open_legs: number;
  stale: boolean;
  filled: boolean;
};

export type PnlSeries = {
  scope: PnlScope;
  mode: PnlMode;
  currency: PnlCurrency;
  interval: PnlInterval;
  count_from: CountFrom;
  strategy_id: number | null;
  account_id: number | null;
  run_id: string | null;
  label: string;
  from: string;
  to: string;
  today: string;
  bars: PnlBar[];
  last: { at: string; close: number; booked: number; open_pnl: number; open_legs: number } | null;
};

export type PnlSpan = { first_day: string; last_day: string };

export type PnlScopes = {
  today: string;
  recent_days: string[];
  modes: Record<PnlMode, ({ currency: PnlCurrency } & PnlSpan)[]>;
  accounts: ({
    account_id: number;
    label: string;
    broker: string | null;
    mode: PnlMode;
    exists: boolean;
    currencies: PnlCurrency[];
  } & PnlSpan)[];
  strategies: ({
    strategy_id: number;
    name: string;
    exists: boolean;
    modes: PnlMode[];
    currencies: PnlCurrency[];
    account_ids: number[];
  } & PnlSpan)[];
  pairs: ({ strategy_id: number; account_id: number; currency: PnlCurrency; mode: PnlMode } & PnlSpan)[];
};

export type PnlFigure = {
  close: number;
  booked: number;
  open_pnl: number;
  open_legs: number;
  high: number;
  low: number;
  stale: boolean;
  at: string;
  spark: number[];
};

export type PnlToday = {
  mode: PnlMode;
  currency: PnlCurrency;
  day: string;
  today: string;
  total: PnlFigure | null;
  strategies: ({ strategy_id: number; name: string; account_ids: number[] } & PnlFigure)[];
  accounts: ({ account_id: number; label: string; broker: string | null } & PnlFigure)[];
};

export const INTERVALS: { id: PnlInterval; label: string; minutes: number }[] = [
  { id: "1m", label: "1m", minutes: 1 },
  { id: "3m", label: "3m", minutes: 3 },
  { id: "5m", label: "5m", minutes: 5 },
  { id: "15m", label: "15m", minutes: 15 },
  { id: "30m", label: "30m", minutes: 30 },
  { id: "1h", label: "1h", minutes: 60 },
  { id: "1d", label: "1D", minutes: 1440 },
];

export const RANGES: { id: PnlRange; label: string; fallback: PnlInterval; smallest: PnlInterval }[] = [
  { id: "1D", label: "Today", fallback: "1m", smallest: "1m" },
  { id: "5D", label: "5D", fallback: "5m", smallest: "1m" },
  { id: "1M", label: "1M", fallback: "30m", smallest: "5m" },
  { id: "3M", label: "3M", fallback: "1h", smallest: "15m" },
  { id: "All", label: "All", fallback: "1d", smallest: "1h" },
];

export function allowedIntervals(range: PnlRange): PnlInterval[] {
  const smallest = RANGES.find((item) => item.id === range)?.smallest ?? "1m";
  const floor = INTERVALS.findIndex((item) => item.id === smallest);
  return INTERVALS.slice(floor).map((item) => item.id);
}

function shiftMonths(day: string, months: number): string {
  const [year, month, date] = day.split("-").map(Number);
  const moved = new Date(Date.UTC(year, month - 1 + months, date));
  return moved.toISOString().slice(0, 10);
}

export function rangeQuery(range: PnlRange, today: string): Record<string, string> {
  if (range === "1D") return { from: today, to: today };
  if (range === "5D") return { days: "5" };
  if (range === "1M") return { from: shiftMonths(today, -1) };
  if (range === "3M") return { from: shiftMonths(today, -3) };
  return { from: "all" };
}

export function rangeStart(range: PnlRange, today: string, scopes: PnlScopes | undefined): string | null {
  if (range === "1D") return today;
  if (range === "5D") {
    const days = scopes?.recent_days.length ? scopes.recent_days : [today];
    return days[Math.min(4, days.length - 1)];
  }
  if (range === "1M") return shiftMonths(today, -1);
  if (range === "3M") return shiftMonths(today, -3);
  return null;
}

export type SeriesTarget = {
  scope: PnlScope;
  mode: PnlMode;
  currency: PnlCurrency;
  strategyId?: number | null;
  accountId?: number | null;
  runId?: string | null;
};

export function seriesPath(
  target: SeriesTarget,
  interval: PnlInterval,
  countFrom: CountFrom,
  extra: Record<string, string>,
): string {
  const params = new URLSearchParams({
    scope: target.scope,
    mode: target.mode,
    currency: target.currency,
    interval,
    count_from: countFrom,
    ...extra,
  });
  if (target.strategyId !== undefined && target.strategyId !== null)
    params.set("strategy_id", String(target.strategyId));
  if (target.accountId !== undefined && target.accountId !== null) params.set("account_id", String(target.accountId));
  if (target.runId) params.set("run_id", target.runId);
  return `/pnl/series?${params.toString()}`;
}

export type MtmSpec =
  | { kind: "all" }
  | { kind: "strategy"; strategyId: number }
  | { kind: "account"; accountId: number }
  | { kind: "pair"; strategyId: number; accountId: number }
  | { kind: "run"; strategyId: number; runId: string; mode: PnlMode; startedAt: string; endedAt: string | null };

export const MAX_SERIES = 6;

export function specKey(spec: MtmSpec): string {
  switch (spec.kind) {
    case "all":
      return "all";
    case "strategy":
      return `s${spec.strategyId}`;
    case "account":
      return `a${spec.accountId}`;
    case "pair":
      return `s${spec.strategyId}a${spec.accountId}`;
    case "run":
      return `r${spec.runId}`;
  }
}

export function accountMode(scopes: PnlScopes | undefined, accountId: number): PnlMode {
  const account = scopes?.accounts.find((item) => item.account_id === accountId);
  if (account) return account.mode;
  return scopes?.pairs.find((item) => item.account_id === accountId)?.mode ?? "live";
}

export function strategyModes(scopes: PnlScopes | undefined, strategyId: number): PnlMode[] {
  return scopes?.strategies.find((item) => item.strategy_id === strategyId)?.modes ?? [];
}

export function specMode(spec: MtmSpec, scopes: PnlScopes | undefined): PnlMode {
  switch (spec.kind) {
    case "run":
      return spec.mode;
    case "account":
    case "pair":
      return accountMode(scopes, spec.accountId);
    case "strategy": {
      const modes = strategyModes(scopes, spec.strategyId);
      return modes.includes("paper") && !modes.includes("live") ? "paper" : "live";
    }
    case "all":
      return "live";
  }
}

export function specTarget(spec: MtmSpec, scopes: PnlScopes | undefined, currency: PnlCurrency): SeriesTarget {
  const base = { mode: specMode(spec, scopes), currency };
  switch (spec.kind) {
    case "all":
      return { ...base, scope: "all" };
    case "strategy":
      return { ...base, scope: "strategy", strategyId: spec.strategyId };
    case "account":
      return { ...base, scope: "account", accountId: spec.accountId };
    case "pair":
      return { ...base, scope: "strategy_account", strategyId: spec.strategyId, accountId: spec.accountId };
    case "run":
      return { ...base, scope: "strategy", strategyId: spec.strategyId, runId: spec.runId };
  }
}

const runDay = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
  timeZone: "Asia/Kolkata",
});
const runDate = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });

export function chartCurrencies(specs: MtmSpec[], scopes: PnlScopes | undefined, since: string | null): PnlCurrency[] {
  if (!scopes) return [];
  const currencies = new Set<PnlCurrency>();
  for (const spec of specs) {
    const mode = specMode(spec, scopes);
    const from = spec.kind === "run" ? runDate.format(new Date(spec.startedAt)) : since;
    const to = spec.kind === "run" && spec.endedAt ? runDate.format(new Date(spec.endedAt)) : null;
    for (const pair of scopes.pairs) {
      if (pair.mode !== mode || (from && pair.last_day < from) || (to && pair.first_day > to)) continue;
      if ("accountId" in spec && pair.account_id !== spec.accountId) continue;
      if ("strategyId" in spec && pair.strategy_id !== spec.strategyId) continue;
      currencies.add(pair.currency);
    }
  }
  return [...currencies].sort();
}

export function runLabel(startedAt: string, endedAt: string | null): string {
  const start = runDay.format(new Date(startedAt)).replace(",", "");
  if (!endedAt) return `Run ${start} → now`;
  const sameDay = runDate.format(new Date(startedAt)) === runDate.format(new Date(endedAt));
  return `Run ${start} → ${sameDay ? istClock(endedAt) : runDay.format(new Date(endedAt)).replace(",", "")}`;
}

export type ChartInput = { key: string; color: number; label: string; bars: PnlBar[] };

export type ChartLine = ChartInput & {
  points: (PnlBar | null)[];
  values: (number | null)[];
  peaks: (number | null)[];
  drawdown: Drawdown | null;
  high: number;
  low: number;
  last: number;
};

export type ChartData = {
  length: number;
  days: string[];
  ats: string[];
  elapsed: boolean;
  lines: ChartLine[];
  gaps: number[];
};

function extremes(values: (number | null)[]): { high: number; low: number; last: number } {
  let high = -1;
  let low = -1;
  let last = -1;
  values.forEach((value, index) => {
    if (value === null) return;
    if (high < 0 || value > (values[high] as number)) high = index;
    if (low < 0 || value < (values[low] as number)) low = index;
    last = index;
  });
  return { high, low, last };
}

function drawdowns(values: (number | null)[], days: string[], daily: boolean) {
  const peaks: (number | null)[] = new Array(values.length).fill(null);
  if (daily) return { peaks, best: null };
  let best: Drawdown | null = null;
  let peak = -1;
  values.forEach((value, index) => {
    if (value === null) return;
    if (peak < 0 || days[index] !== days[peak] || value > (values[peak] as number)) peak = index;
    const top = values[peak] as number;
    peaks[index] = top;
    const amount = top - value;
    if (amount > 0 && (best === null || amount > best.amount)) best = { peak, trough: index, amount };
  });
  return { peaks, best };
}

export function chartData(inputs: ChartInput[], interval: PnlInterval, elapsed: boolean): ChartData {
  const daily = interval === "1d";
  let slots: { key: string; day: string; at: string }[];
  if (elapsed) {
    const length = Math.max(0, ...inputs.map((input) => input.bars.length));
    slots = Array.from({ length }, (_, index) => {
      const bar = inputs.find((input) => input.bars[index])?.bars[index];
      return { key: String(index), day: bar?.day ?? "", at: bar?.at ?? "" };
    });
  } else {
    const seen = new Map<string, { key: string; day: string; at: string }>();
    for (const input of inputs) {
      for (const bar of input.bars) {
        if (!daily && bar.filled) continue;
        const key = daily ? bar.day : bar.at;
        if (!seen.has(key)) seen.set(key, { key, day: bar.day, at: bar.at });
      }
    }
    slots = [...seen.values()].sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
  }
  const days = slots.map((slot) => slot.day);
  const lines = inputs.map((input) => {
    let points: (PnlBar | null)[];
    if (elapsed) {
      points = slots.map((_, index) => input.bars[index] ?? null);
    } else {
      const byKey = new Map(input.bars.map((bar) => [daily ? bar.day : bar.at, bar]));
      let carry: PnlBar | null = null;
      points = slots.map((slot) => {
        const bar = byKey.get(slot.key);
        if (bar) {
          carry = bar;
          return bar;
        }
        if (!daily && carry !== null && carry.day === slot.day) return carry;
        return null;
      });
    }
    const values = points.map((point) => (point ? point.close : null));
    const { peaks, best } = drawdowns(values, days, daily);
    const { high, low, last } = extremes(values);
    return { ...input, points, values, peaks, drawdown: best, high, low, last };
  });
  const step = (INTERVALS.find((item) => item.id === interval)?.minutes ?? 1) * 60_000;
  const gaps =
    elapsed || daily
      ? []
      : slots.flatMap((slot, index) =>
          index > 0 &&
          slot.day === slots[index - 1].day &&
          Date.parse(slot.at) - Date.parse(slots[index - 1].at) > step
            ? [index]
            : [],
        );
  return { length: slots.length, days, ats: slots.map((slot) => slot.at), elapsed, lines, gaps };
}

export function elapsedLabel(index: number, interval: PnlInterval): string {
  const minutes = index * (INTERVALS.find((item) => item.id === interval)?.minutes ?? 1);
  if (interval === "1d") return `Day ${index + 1}`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours === 0) return `+${rest}m`;
  return rest === 0 ? `+${hours}h` : `+${hours}h ${String(rest).padStart(2, "0")}m`;
}

export type MaKind = "SMA" | "EMA";
export type MovingAverage = { id: string; kind: MaKind; period: number; color: number };

export const MA_COLORS = 5;

export function movingAverage(values: number[], kind: MaKind, period: number): (number | null)[] {
  const out: (number | null)[] = new Array(values.length).fill(null);
  if (period < 1 || values.length < period) return out;
  if (kind === "SMA") {
    let sum = 0;
    for (let i = 0; i < values.length; i += 1) {
      sum += values[i];
      if (i >= period) sum -= values[i - period];
      if (i >= period - 1) out[i] = sum / period;
    }
    return out;
  }
  const k = 2 / (period + 1);
  let ema = values.slice(0, period).reduce((a, b) => a + b, 0) / period;
  out[period - 1] = ema;
  for (let i = period; i < values.length; i += 1) {
    ema = values[i] * k + ema * (1 - k);
    out[i] = ema;
  }
  return out;
}

export type Drawdown = { peak: number; trough: number; amount: number };

const IST = "Asia/Kolkata";
const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: IST });
const dayShort = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
const dayLong = new Intl.DateTimeFormat("en-GB", {
  weekday: "short",
  day: "numeric",
  month: "short",
  year: "numeric",
  timeZone: "UTC",
});
const dayWeek = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });

export function istClock(at: string): string {
  return clock.format(new Date(at));
}

export function dayLabel(day: string, style: "short" | "week" | "long" = "short"): string {
  const date = new Date(`${day}T00:00:00Z`);
  return (style === "long" ? dayLong : style === "week" ? dayWeek : dayShort).format(date);
}

export function istMinuteOfDay(at: string): number {
  const [hours, minutes] = istClock(at).split(":").map(Number);
  return hours * 60 + minutes;
}

export type PriceSpec =
  | { kind: "key"; key: string; label: string }
  | { kind: "future"; underlying: string; segment: string; label: string };

export type PriceBar = { at: string; day: string; close: number };

export type PriceSeries = { label: string; interval: PnlInterval; bars: PriceBar[] };

export type PriceLine = { label: string; values: (number | null)[]; last: number };

export function priceKey(spec: PriceSpec): string {
  return spec.kind === "key" ? `p${spec.key}` : `f${spec.segment}:${spec.underlying}`;
}

export function pricePath(spec: PriceSpec, interval: PnlInterval, from: string, to: string): string {
  const params = new URLSearchParams({ interval, from, to });
  if (spec.kind === "key") params.set("key", spec.key);
  else {
    params.set("underlying", spec.underlying);
    params.set("segment", spec.segment);
  }
  return `/pnl/price?${params.toString()}`;
}

export function priceLine(data: ChartData, bars: PriceBar[], interval: PnlInterval, label: string): PriceLine {
  const daily = interval === "1d";
  const values: (number | null)[] = new Array(data.length).fill(null);
  let next = 0;
  let held: PriceBar | null = null;
  for (let index = 0; index < data.length; index += 1) {
    const day = data.days[index];
    const at = data.ats[index];
    while (next < bars.length && (daily ? bars[next].day <= day : bars[next].at <= at)) {
      held = bars[next];
      next += 1;
    }
    values[index] = held && held.day === day ? held.close : null;
  }
  let last = -1;
  values.forEach((value, index) => {
    if (value !== null) last = index;
  });
  return { label, values, last };
}

export type MtmOrigin = Extract<MtmSpec, { kind: "all" | "strategy" | "account" }>;

function recent<T extends PnlSpan>(items: T[]): T[] {
  return [...items].sort((a, b) => (a.last_day < b.last_day ? 1 : a.last_day > b.last_day ? -1 : 0)).slice(0, MAX_SERIES - 1);
}

export function defaultSpecs(
  origin: MtmOrigin,
  scopes: PnlScopes,
  currency: PnlCurrency,
  since: string | null = null,
): MtmSpec[] {
  const gone = new Set([
    ...scopes.strategies.filter((item) => !item.exists).map((item) => `s${item.strategy_id}`),
    ...scopes.accounts.filter((item) => !item.exists).map((item) => `a${item.account_id}`),
  ]);
  const active = (item: PnlSpan) => since === null || item.last_day >= since;
  const pairs = scopes.pairs.filter(
    (pair) =>
      pair.currency === currency &&
      active(pair) &&
      !gone.has(`s${pair.strategy_id}`) &&
      !gone.has(`a${pair.account_id}`),
  );
  if (origin.kind === "strategy") {
    const own = recent(pairs.filter((pair) => pair.strategy_id === origin.strategyId));
    const mode = specMode(origin, scopes);
    const same = own.filter((pair) => pair.mode === mode);
    const other = own.filter((pair) => pair.mode !== mode);
    const shown = [...(same.length > 1 ? same : []), ...other].sort(
      (a, b) => Number(a.mode === "paper") - Number(b.mode === "paper") || a.account_id - b.account_id,
    );
    return [origin, ...shown.map((pair): MtmSpec => ({ kind: "pair", strategyId: origin.strategyId, accountId: pair.account_id }))];
  }
  if (origin.kind === "account") {
    const own = pairs.filter((pair) => pair.account_id === origin.accountId);
    if (own.length < 2) return [origin];
    return [
      origin,
      ...recent(own).map((pair): MtmSpec => ({ kind: "pair", strategyId: pair.strategy_id, accountId: origin.accountId })),
    ];
  }
  const accounts = scopes.accounts.filter(
    (account) =>
      account.mode === "live" && account.exists && active(account) && account.currencies.includes(currency),
  );
  if (accounts.length < 2) return [origin];
  return [
    origin,
    ...recent(accounts).map((account): MtmSpec => ({ kind: "account", accountId: account.account_id })),
  ];
}
