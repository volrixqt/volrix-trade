"use client";

import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react";

import { type AccountFunds, type ApiError, type FundsRow, type FundsSettings, api, toApiError } from "@/lib/api";
import type { DeltaView } from "@/lib/display-currency";

export function useFunds<T>(path: string) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<ApiError>();
  const [loading, setLoading] = useState(true);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let active = true;
    api<T>(path).then(
      (answer) => {
        if (!active) return;
        setData(answer);
        setError(undefined);
        setLoading(false);
      },
      (failure: unknown) => {
        if (!active) return;
        setError(toApiError(failure));
        setLoading(false);
      },
    );
    return () => {
      active = false;
    };
  }, [path, version]);

  const reload = useCallback(() => {
    setLoading(true);
    setVersion((value) => value + 1);
  }, []);
  return { data, error, loading, reload };
}

export type FundsCurrency = FundsSettings["delta_currency"];

const DEFAULT_SETTINGS: FundsSettings = { delta_currency: "INR", usd_inr: "80" };

let settings: FundsSettings | null = null;
let asked = false;
const listeners = new Set<() => void>();

function publish(next: FundsSettings) {
  settings = next;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  if (!asked) {
    asked = true;
    api<FundsSettings>("/settings/funds").then(publish, () => {
      asked = false;
    });
  }
  return () => {
    listeners.delete(listener);
  };
}

function snapshot(): FundsSettings | null {
  return settings;
}

function serverSnapshot(): FundsSettings | null {
  return null;
}

export function useFundsSettings(): { settings: FundsSettings; loaded: boolean } {
  const current = useSyncExternalStore(subscribe, snapshot, serverSnapshot);
  return { settings: current ?? DEFAULT_SETTINGS, loaded: current !== null };
}

export async function saveFundsCurrency(delta_currency: FundsCurrency): Promise<FundsSettings> {
  const saved = await api<FundsSettings>("/settings/funds", { method: "PUT", body: { delta_currency } });
  publish(saved);
  return saved;
}

const hourMinute = new Intl.DateTimeFormat("en-IN", {
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
  timeZone: "Asia/Kolkata",
});

export function hasFunds(funds: AccountFunds | undefined): boolean {
  return Boolean(funds && (funds.state === "ok" || (funds.stale && funds.rows.length > 0)));
}

export function fundsProblem(funds: AccountFunds): string | null {
  return [funds.error, funds.said].filter(Boolean).join(" ") || null;
}

export function staleFunds(funds: AccountFunds | undefined): { asOf: string; title: string } | null {
  if (!funds || funds.state === "ok" || !funds.stale || !funds.read_at) return null;
  const at = hourMinute.format(new Date(funds.read_at));
  return {
    asOf: `as of ${at}`,
    title: `Last read from ${funds.broker_name} at ${at} IST. Reading it now failed: ${fundsProblem(funds) || "no answer"}`,
  };
}

export function rateText(rate: string): string {
  return `₹${Number(rate).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

function inRupees(row: FundsRow): FundsRow {
  if (!row.inr) return row;
  const { rate, ...figures } = row.inr;
  return {
    ...figures,
    segment: row.segment === row.currency ? `${row.currency} wallet at ${rateText(rate)}/$` : row.segment,
    currency: "INR",
    inr: null,
  };
}

export function convertedRate(funds: AccountFunds | undefined): string | null {
  return funds?.rows.find((row) => row.inr)?.inr?.rate ?? null;
}

export function shownFunds(funds: AccountFunds, currency: FundsCurrency): AccountFunds {
  const rate = convertedRate(funds);
  if (currency !== "INR" || rate === null) return funds;
  return {
    ...funds,
    rows: funds.rows.filter((row) => row.inr || row.currency !== "INR").map(inRupees),
    note: `${funds.broker_name} reports USD; shown in rupees at ${rateText(rate)} per $.`,
  };
}

export function useShownFunds() {
  const { settings: current } = useFundsSettings();
  return useCallback(
    (funds: AccountFunds | undefined) => (funds ? shownFunds(funds, current.delta_currency) : funds),
    [current.delta_currency],
  );
}

export function useDeltaView(): DeltaView {
  const { settings: current } = useFundsSettings();
  const rate = Number(current.usd_inr) || 80;
  const inr = current.delta_currency === "INR";
  return useMemo(() => ({ inr, rate }), [inr, rate]);
}
