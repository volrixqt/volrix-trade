"use client";

import { useEffect, useMemo, useState } from "react";

export type TickerSymbol = { key: string; label: string };
export type TickerStraddle = { segment: string; underlying: string; expiry: string };
export type TickerItem = ({ kind: "symbol" } & TickerSymbol) | ({ kind: "straddle" } & TickerStraddle);
export type TickerSettings = {
  items: TickerItem[];
  symbols: TickerSymbol[];
  straddles: TickerStraddle[];
  saved: boolean;
};
export type AvailableStraddle = { segment: string; underlying: string; expiry: string };

export type SymbolPrice = {
  price: number | null;
  ts: number | null;
  prev_close?: number | null;
  symbol?: string;
  name?: string;
  type?: string;
  expiry?: string | null;
};

export type StraddlePrice = {
  segment: string;
  underlying: string;
  expiry?: string;
  error?: string;
  spot_key?: string | null;
  spot?: number | null;
  spot_prev_close?: number | null;
  open?: number | null;
  strikes?: number;
  strike?: number;
  ce?: number;
  pe?: number;
  price?: number;
  forward?: number;
  ts?: number;
};

export type TickerState = {
  symbols: Record<string, SymbolPrice>;
  straddles: Record<string, StraddlePrice>;
  live: boolean;
  connected: boolean;
  at: number | null;
};

export const NEAREST = "nearest";
const SILENT_MS = 25_000;
const RETRY_MS = 4000;

export function straddleId(spec: TickerStraddle): string {
  return `${spec.segment}|${spec.underlying}|${spec.expiry}`;
}

export function expiryLabel(expiry: string | undefined | null): string {
  if (!expiry || expiry === NEAREST) return "nearest";
  const [year, month, day] = expiry.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day)).toLocaleDateString("en-IN", {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
}

const EMPTY: TickerState = { symbols: {}, straddles: {}, live: false, connected: false, at: null };

export function useTicker(keys: string[], straddles: TickerStraddle[], enabled = true): TickerState {
  const symbolsParam = keys.join(",");
  const straddlesParam = straddles.map(straddleId).join(",");
  const query = useMemo(() => {
    const params = new URLSearchParams();
    if (symbolsParam) params.set("symbols", symbolsParam);
    if (straddlesParam) params.set("straddles", straddlesParam);
    return params.toString();
  }, [symbolsParam, straddlesParam]);
  const [state, setState] = useState<TickerState>(EMPTY);

  useEffect(() => {
    if (!enabled || !query || typeof EventSource === "undefined") return;
    let source: EventSource | null = null;
    let closed = false;
    let retry: number | null = null;
    let lastEvent = Date.now();

    function connect() {
      retry = null;
      if (closed || source || document.visibilityState === "hidden") return;
      lastEvent = Date.now();
      source = new EventSource(`/api/ticker/stream?${query}`);
      source.addEventListener("snapshot", (event) => {
        lastEvent = Date.now();
        try {
          const data = JSON.parse((event as MessageEvent<string>).data) as {
            connected: boolean;
            symbols: Record<string, SymbolPrice>;
            straddles: Record<string, StraddlePrice>;
          };
          setState({
            symbols: data.symbols,
            straddles: data.straddles,
            live: true,
            connected: data.connected,
            at: Date.now(),
          });
        } catch {
          setState((current) => ({ ...current, live: false }));
        }
      });
      source.addEventListener("ticks", (event) => {
        lastEvent = Date.now();
        try {
          const data = JSON.parse((event as MessageEvent<string>).data) as {
            connected: boolean;
            symbols: Record<string, { price: number; ts: number }>;
            straddles: Record<string, Partial<StraddlePrice>>;
            at: number;
          };
          setState((current) => {
            const symbols = { ...current.symbols };
            for (const [key, value] of Object.entries(data.symbols)) symbols[key] = { ...symbols[key], ...value };
            const next = { ...current.straddles };
            for (const [id, value] of Object.entries(data.straddles)) next[id] = { ...next[id], ...value };
            return { symbols, straddles: next, live: true, connected: data.connected, at: data.at };
          });
        } catch {
          setState((current) => ({ ...current, live: false }));
        }
      });
      source.onerror = () => {
        setState((current) => ({ ...current, live: false }));
        if (source?.readyState === EventSource.CLOSED) reconnectLater();
      };
    }

    function reconnectLater() {
      source?.close();
      source = null;
      if (!closed && retry === null) retry = window.setTimeout(connect, RETRY_MS);
    }

    const watchdog = window.setInterval(() => {
      if (source && Date.now() - lastEvent > SILENT_MS) {
        setState((current) => ({ ...current, live: false }));
        reconnectLater();
      }
    }, 5000);

    function onVisibility() {
      if (document.visibilityState === "hidden") {
        source?.close();
        source = null;
        if (retry !== null) window.clearTimeout(retry);
        retry = null;
        setState((current) => ({ ...current, live: false }));
      } else {
        connect();
      }
    }

    document.addEventListener("visibilitychange", onVisibility);
    connect();
    return () => {
      closed = true;
      source?.close();
      document.removeEventListener("visibilitychange", onVisibility);
      window.clearInterval(watchdog);
      if (retry !== null) window.clearTimeout(retry);
    };
  }, [query, enabled]);

  return enabled && query ? state : EMPTY;
}

export function change(price: number | null | undefined, base: number | null | undefined) {
  if (price === null || price === undefined || base === null || base === undefined || base === 0) return null;
  const amount = price - base;
  return { amount, percent: (amount / base) * 100 };
}
