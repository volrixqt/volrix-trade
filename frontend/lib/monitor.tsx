"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";

import { api, type CountFrom, type Currency, type MonitorSummary, type Money, type MoneyByCurrency } from "./api";

type MonitorState = {
  /** With today's P&L. */
  data: MonitorSummary | null;
  streaming: boolean;
  error: string | null;
  updatedAt: number | null;
  refresh: () => void;
};

const POLL_MS = 2000;
const SILENT_MS = 15_000;

const MonitorContext = createContext<MonitorState & { fromEntry: MonitorSummary | null }>({
  data: null,
  fromEntry: null,
  streaming: false,
  error: null,
  updatedAt: null,
  refresh: () => undefined,
});

function dayMoney(money: MoneyByCurrency): MoneyByCurrency {
  return Object.fromEntries(
    Object.entries(money).map(([currency, item]) => [currency as Currency, item.day ?? item]),
  );
}

function ofToday(data: MonitorSummary): MonitorSummary {
  const day = <T extends { money: MoneyByCurrency }>(row: T): T => ({ ...row, money: dayMoney(row.money) });
  return {
    ...data,
    totals: { live: dayMoney(data.totals.live), paper: dayMoney(data.totals.paper) },
    accounts: data.accounts.map((account) => ({ ...day(account), strategies: account.strategies.map(day) })),
    strategies: data.strategies.map((strategy) => ({ ...day(strategy), accounts: strategy.accounts.map(day) })),
  };
}

// The choice between today's P&L and the P&L from entry, shared by the dashboard and the top bar. It isn't saved,
// so a page always opens on today's.
let pnlView: CountFrom = "today";
const viewListeners = new Set<() => void>();

function watchView(listener: () => void) {
  viewListeners.add(listener);
  return () => {
    viewListeners.delete(listener);
  };
}

export function usePnlView(): [CountFrom, () => void] {
  const view = useSyncExternalStore<CountFrom>(watchView, () => pnlView, () => "today");
  const swap = useCallback(() => {
    pnlView = pnlView === "today" ? "entry" : "today";
    viewListeners.forEach((listener) => listener());
  }, []);
  return [view, swap];
}

export const PNL_VIEW_NAMES: Record<CountFrom, string> = { today: "P&L today", entry: "P&L from entry" };

export function MonitorProvider({ enabled, children }: { enabled: boolean; children: ReactNode }) {
  const [data, setData] = useState<MonitorSummary | null>(null);
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);
  const timer = useRef<number | null>(null);

  const accept = useCallback((next: MonitorSummary) => {
    setData(next);
    setUpdatedAt(Date.now());
    setError(null);
  }, []);

  const refresh = useCallback(() => {
    api<MonitorSummary>("/monitor/summary").then(accept, (reason: unknown) =>
      setError(reason instanceof Error ? reason.message : "Couldn't load the live book."),
    );
  }, [accept]);

  useEffect(() => {
    if (!enabled) return;
    let source: EventSource | null = null;
    let closed = false;
    let lastEvent = 0;
    let retry: number | null = null;

    function poll() {
      if (timer.current !== null) return;
      refresh();
      timer.current = window.setInterval(() => {
        if (document.visibilityState === "visible") refresh();
      }, POLL_MS);
    }

    function stopPolling() {
      if (timer.current !== null) window.clearInterval(timer.current);
      timer.current = null;
    }

    function connect() {
      if (closed || typeof EventSource === "undefined") {
        poll();
        return;
      }
      retry = null;
      lastEvent = Date.now();
      source = new EventSource("/api/monitor/stream");
      source.addEventListener("summary", (event) => {
        lastEvent = Date.now();
        try {
          accept(JSON.parse((event as MessageEvent<string>).data) as MonitorSummary);
          setStreaming(true);
          stopPolling();
        } catch {
          setStreaming(false);
        }
      });
      source.addEventListener("problem", () => {
        lastEvent = Date.now();
        setStreaming(false);
        poll();
      });
      source.onerror = () => {
        setStreaming(false);
        poll();
        if (source?.readyState === EventSource.CLOSED) reconnectLater();
      };
    }

    function reconnectLater() {
      source?.close();
      source = null;
      if (!closed && retry === null) retry = window.setTimeout(connect, 5000);
    }

    const watchdog = window.setInterval(() => {
      if (source && Date.now() - lastEvent > SILENT_MS) {
        setStreaming(false);
        poll();
        reconnectLater();
      }
    }, 5000);

    connect();
    return () => {
      closed = true;
      source?.close();
      stopPolling();
      window.clearInterval(watchdog);
      if (retry !== null) window.clearTimeout(retry);
    };
  }, [accept, refresh, enabled]);

  const today = useMemo(() => (data ? ofToday(data) : null), [data]);
  return (
    <MonitorContext.Provider value={{ data: today, fromEntry: data, streaming, error, updatedAt, refresh }}>
      {children}
    </MonitorContext.Provider>
  );
}

export function useMonitor(): MonitorState {
  return useContext(MonitorContext);
}

/** The live book with the P&L the user chose to see: today's or from entry. */
export function useShownMonitor(): MonitorState {
  const state = useContext(MonitorContext);
  const [view] = usePnlView();
  return view === "entry" ? { ...state, data: state.fromEntry } : state;
}

const formats: Record<string, Intl.NumberFormat> = {
  INR: new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 }),
  USD: new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2 }),
};

const COMPACT_STEPS: Record<string, [number, string][]> = {
  INR: [
    [1e7, "Cr"],
    [1e5, "L"],
    [1e3, "K"],
  ],
  USD: [
    [1e6, "M"],
    [1e3, "K"],
  ],
};

const COMPACT_SYMBOL: Record<string, string> = { INR: "₹", USD: "$" };

const twoPlaces = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export function formatCompactMoney(value: number, currency: string, signed = true): string {
  const size = Math.abs(value);
  const [divisor, suffix] = (COMPACT_STEPS[currency] ?? COMPACT_STEPS.INR).find(
    ([step]) => Math.round((size / step) * 100) >= 100,
  ) ?? [1, ""];
  const text = `${COMPACT_SYMBOL[currency] ?? COMPACT_SYMBOL.INR}${twoPlaces.format(size / divisor)}${suffix}`;
  const rounded = Math.round((size / divisor) * 100);
  if (rounded === 0) return text;
  if (value < 0) return `−${text}`;
  return signed ? `+${text}` : text;
}

const upToTwoPlaces = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });

export function formatShortMoney(value: number, currency: string): string {
  const size = Math.abs(value);
  const [divisor, suffix] = (COMPACT_STEPS[currency] ?? COMPACT_STEPS.INR).find(
    ([step]) => Math.round((size / step) * 100) >= 100,
  ) ?? [1, ""];
  const text = `${COMPACT_SYMBOL[currency] ?? COMPACT_SYMBOL.INR}${upToTwoPlaces.format(size / divisor)}${suffix}`;
  return value < 0 && Math.round((size / divisor) * 100) !== 0 ? `−${text}` : text;
}

export function formatMoney(value: number, currency: string, signed = true): string {
  const text = (formats[currency] ?? formats.INR).format(Math.abs(value));
  if (!signed) return value < 0 ? `−${text}` : text;
  return value > 0 ? `+${text}` : value < 0 ? `−${text}` : text;
}

const DIGITS: Record<string, number> = { INR: 0, USD: 2 };

export function roundMoney(value: number, currency: string): number {
  const factor = 10 ** (DIGITS[currency] ?? 0);
  const rounded = Math.round(Math.abs(value) * factor) / factor;
  return value < 0 && rounded !== 0 ? -rounded : rounded;
}

export function shownMoney(item: Money, currency: string): Money {
  const open = roundMoney(item.open, currency);
  const booked = roundMoney(item.booked, currency);
  return { ...item, open, booked, total: roundMoney(open + booked, currency) };
}

export function moneyEntries(money: MoneyByCurrency): [string, Money][] {
  return (["INR", "USD"] as const).filter((c) => money[c]).map((c) => [c, money[c] as Money]);
}

export function tone(value: number): "up" | "down" | "flat" {
  return value > 0 ? "up" : value < 0 ? "down" : "flat";
}
