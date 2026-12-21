"use client";

import { useEffect, useState } from "react";

import { ApiError, api, type InstrumentSourceStatus, type InstrumentStatus } from "@/lib/api";
import { useApi } from "@/lib/use-api";

const POLL_MS = 1500;

export function useInstrumentStatus() {
  const status = useApi<InstrumentStatus>("/instruments/status");
  const [startedAt, setStartedAt] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const { data, reload, setData } = status;

  useEffect(() => {
    if (!data?.running) return;
    const timer = setTimeout(reload, POLL_MS);
    return () => clearTimeout(timer);
  }, [data, reload]);

  async function start(broker?: string) {
    setFailure(null);
    setStarting(true);
    try {
      const started = await api<InstrumentStatus>("/instruments/refresh", { body: broker ? { broker } : {} });
      setStartedAt(started.running_since);
      setData(started);
    } catch (error) {
      setFailure(error instanceof ApiError ? error.message : "Couldn't start the update. Try again.");
      reload();
    } finally {
      setStarting(false);
    }
  }

  const running = starting || !!data?.running;
  const finished = startedAt !== null && data !== undefined && !data.running;
  return { status, running, finished, failure, start };
}

export function sourceTone(source: InstrumentSourceStatus) {
  if (source.last_error) return { tone: "danger" as const, label: "Update failed" };
  if (source.up_to_date) return { tone: "success" as const, label: "Up to date" };
  if (source.last_success_at) return { tone: "warning" as const, label: "Not updated today" };
  return { tone: "neutral" as const, label: "Never downloaded" };
}
