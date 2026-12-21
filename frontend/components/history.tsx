"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type ReactNode } from "react";

import {
  ApiError,
  api,
  candlesPath,
  continuousCandlesPath,
  historyApi,
  historyInstrumentsPath,
  type BackfillRun,
  type BackfillService,
  type Candle,
  type Candles,
  type ContinuousCandle,
  type ContinuousCandles,
  type ContinuousSeries,
  type HistoryAccountRun,
  type HistoryGreeksStep,
  type HistoryInstrument,
  type HistoryInstruments,
  type HistoryKind,
  type HistoryRun,
  type HistoryStatus,
  type Schedules,
} from "@/lib/api";
import { formatBytes, formatCount, formatDate, formatIstFull, formatIstMoment } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { BrokerMark } from "./broker-mark";
import { ConnDialog } from "./conn-dialog";
import { BROKER_NAMES } from "./instrument-browse";
import { SettingsLink } from "./settings";
import { SortHeader } from "./sortable";
import { MessageList } from "./stream-editor";
import { backfillText } from "./stream-live";
import { Button, Notice, PageHeader, Skeleton, StatusPill, type Tone } from "./ui";

const KINDS: { kind: HistoryKind; label: string }[] = [
  { kind: "spot", label: "Spot" },
  { kind: "equity", label: "Equity" },
  { kind: "future", label: "Futures" },
  { kind: "option", label: "Options" },
];

const KIND_LABEL: Record<string, string> = Object.fromEntries(KINDS.map((item) => [item.kind, item.label]));

const CONTINUOUS = "continuous";
const DAILY = "daily";

const MARKETS = [
  { key: "NSE_EQ", label: "NSE cash", always: true },
  { key: "BSE_EQ", label: "BSE cash", always: false },
  { key: "NSE_FO", label: "NSE F&O", always: true },
  { key: "BSE_FO", label: "BSE F&O", always: true },
  { key: "MCX_FO", label: "MCX", always: true },
  { key: "DELTA_FO", label: "Delta", always: false },
];

const MARKET_LABEL: Record<string, string> = Object.fromEntries(MARKETS.map((market) => [market.key, market.label]));

const SERVICE_STATE: Record<string, { tone: Tone; label: string }> = {
  planning: { tone: "info", label: "Planning" },
  downloading: { tone: "info", label: "Downloading" },
  stopping: { tone: "info", label: "Stopping" },
};

const RUN_STATE: Record<string, string> = {
  done: "Done",
  stopped: "Stopped",
  failed: "Failed",
};

const REASONS: Record<string, string> = {
  startup: "at start-up",
  manual: "Download now",
  retry: "retry after a failure",
  schedule: "schedule",
  "schedule nse_bse": "schedule, NSE and BSE",
  "schedule mcx": "schedule, MCX",
  queued: "queued",
};

const PAGE = 30;
const SCAN = 1000;
const MAX_SCAN = 20000;
const SOURCES_SHOWN = 3;
const CANDLE_LIMITS = [100, 375, 1000];
const RANKS = [
  { rank: 1, label: "I" },
  { rank: 2, label: "II" },
  { rank: 3, label: "III" },
];
const MAX_ERRORS = 5;

const minuteFormat = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
  timeZone: "Asia/Kolkata",
});

const clockFormat = new Intl.DateTimeFormat("en-GB", {
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
  timeZone: "Asia/Kolkata",
});

const dayFormat = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });

const FORWARD_SOURCE: Record<string, string> = {
  parity: "ATM call and put of this minute",
  alternate: "Nearest strike with both a call and a put this minute",
  carried: "Carried from the last minute that had a value",
  fallback: "No future price: strike with the closest call and put",
  future: "No call and put pair yet: the future's close",
  index: "The reference index this minute (Delta Exchange)",
  none: "No value",
};

type Picked = { type: "instrument"; instrument: HistoryInstrument } | { type: "series"; series: ContinuousSeries };

type Next = { at: string; label: string } | null;

function price(value: number): string {
  return value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function decimal(value: number | null | undefined, digits: number): string {
  return value === null || value === undefined ? "—" : value.toFixed(digits);
}

function percent(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : `${(value * 100).toFixed(2)}%`;
}

function range(first: string | null | undefined, last: string | null | undefined): string {
  if (!first && !last) return "—";
  return `${formatDate(first)} – ${formatDate(last)}`;
}

function dayText(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(`${value}T00:00:00Z`);
  return date.getUTCFullYear() === new Date().getUTCFullYear() ? dayFormat.format(date) : formatDate(value);
}

function message(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback;
}

function reasonText(reason: string | null | undefined): string | null {
  if (!reason) return null;
  return REASONS[reason] ?? reason;
}

function plural(count: number, one: string, many: string): string {
  return `${formatCount(count)} ${count === 1 ? one : many}`;
}

function marketLabel(segment: string): string {
  return MARKET_LABEL[segment] ?? segment;
}

function seriesId(series: { segment: string; underlying: string }): string {
  return `${series.segment}:${series.underlying}`;
}

function sinceText(since: string | null): string {
  return since ? `Exact from ${formatDate(since)}` : "Not available yet";
}

function seriesRows(series: ContinuousSeries): number {
  return series.contracts.reduce((sum, contract) => sum + (contract.rows ?? 0), 0);
}

function lastRunOf(status: HistoryStatus | null): HistoryRun | null {
  return status?.last_run ?? status?.service?.last ?? null;
}

function runText(run: HistoryRun): string {
  const state = run.state === "done" && run.failed > 0 ? "Done with failures" : (RUN_STATE[run.state] ?? run.state);
  const reason = reasonText(run.reason);
  return `${state} ${formatIstMoment(run.finished_at ?? run.started_at)}${reason ? ` (${reason})` : ""}: ${formatCount(run.done)} of ${plural(run.items, "instrument", "instruments")}, ${plural(run.rows, "candle", "candles")}, ${plural(run.requests, "request", "requests")}, ${formatCount(run.failed)} failed${run.skipped ? `, ${formatCount(run.skipped)} not reached` : ""}.`;
}

function greeksText(
  step: HistoryGreeksStep | undefined,
  store: HistoryStatus["store"],
): { short: string; full: string } | null {
  const stored = store?.greeks;
  if (!step && !stored) return null;
  if (step?.state === "calculating") {
    const unit = step.unit;
    const doing = unit ? `${unit.name}, ${formatDate(unit.start)} – ${formatDate(unit.end)}` : "starting";
    return {
      short: `Greeks: calculating ${unit ? unit.name : ""}`.trim(),
      full: `Calculating Greeks: ${doing}. ${plural(step.done, "batch", "batches")} done, ${formatCount(step.pending)} waiting.`,
    };
  }
  if (step?.available === false) {
    const text = "Greeks for the stored option candles need the history service to run the greeks image.";
    return { short: "Greeks: not available", full: text };
  }
  const days = stored?.days ?? 0;
  const pending = stored?.pending ?? step?.pending ?? 0;
  if (days) {
    return {
      short: `Greeks: ${plural(days, "day", "days")}${pending ? `, ${formatCount(pending)} batches waiting` : ""}`,
      full: `Greeks calculated for ${plural(days, "day", "days")} (${plural(stored?.rows ?? 0, "option candle", "option candles")}, ${plural(stored?.straddles ?? 0, "ATM straddle candle", "ATM straddle candles")})${pending ? `; ${formatCount(pending)} batches waiting` : ""}.`,
    };
  }
  if (pending) {
    const text = `Greeks: ${formatCount(pending)} batches waiting for the next run.`;
    return { short: `Greeks: ${formatCount(pending)} batches waiting`, full: text };
  }
  return null;
}

function backfillDoing(service: BackfillService | undefined): string | null {
  const current = service?.current ?? null;
  if (!current) return null;
  const doing =
    service?.state === "waiting"
      ? `waiting for the broker's candles up to ${current.to ? clockFormat.format(current.to) : "—"}`
      : service?.state === "planning"
        ? "planning"
        : `${formatCount(current.done ?? 0)} of ${formatCount(current.items ?? current.requested)} done, ${formatCount(current.failed ?? 0)} failed, ${formatCount((current.filled ?? 0) + (current.replaced ?? 0))} minutes written`;
  return `Backfilling ${formatCount(current.requested)} instruments (${current.reason}): ${doing}.${service?.queued ? ` ${formatCount(service.queued)} more waiting.` : ""}`;
}

function backfillShort(
  service: BackfillService | undefined,
  runs: BackfillRun[],
): { short: string; full: string } | null {
  const doing = backfillDoing(service);
  if (doing) return { short: `Backfilling ${formatCount(service?.current?.requested ?? 0)} instruments`, full: doing };
  const run = runs[0];
  if (!run) return null;
  const at = run.finished_at ? clockFormat.format(new Date(run.finished_at)) : "—";
  const short =
    run.state === "failed"
      ? `Backfill ${at} failed`
      : `Backfill ${at}: ${formatCount(run.done ?? 0)} instruments, ${formatCount(run.filled ?? 0)} minutes filled${run.failed ? `, ${formatCount(run.failed)} failed` : ""}`;
  return { short, full: backfillText(run) };
}

type Headline = { tone: Tone; label: string; mode: string | null; title?: string };

function headline(status: HistoryStatus | null, failure: string | null, next: Next): Headline {
  const nextText = next ? `next ${formatIstMoment(next.at)}` : null;
  if (!status)
    return failure
      ? { tone: "danger", label: "Not answering", mode: null }
      : { tone: "neutral", label: "Checking…", mode: null };
  const service = status.service;
  if (!status.reachable || !service) return { tone: "danger", label: "Not running", mode: nextText };
  const state = SERVICE_STATE[service.state];
  if (state) {
    const reason = reasonText(service.reason);
    return {
      ...state,
      mode: service.started_at ? `started ${formatIstMoment(service.started_at)}` : null,
      title: [service.started_at && `Started ${formatIstFull(service.started_at)}`, reason && `Reason: ${reason}`]
        .filter(Boolean)
        .join(" · "),
    };
  }
  if (!status.enabled) return { tone: "neutral", label: "Off", mode: "downloads switched off" };
  if (service.retry_at)
    return { tone: "danger", label: "Failed", mode: `retrying ${formatIstMoment(service.retry_at)}` };
  if (service.greeks?.state === "calculating") return { tone: "info", label: "Calculating Greeks", mode: null };
  if (service.queued) return { tone: "info", label: "Queued", mode: "a download is waiting" };
  const run = lastRunOf(status);
  const parts = [run && `last run ${formatIstMoment(run.finished_at ?? run.started_at)}`, nextText].filter(Boolean);
  const title = [run && `Last run: ${runText(run)}`, next && `Next download: ${formatIstFull(next.at)} (${next.label})`]
    .filter(Boolean)
    .join("\n");
  if (run?.state === "failed") return { tone: "danger", label: "Failed", mode: parts.join(" · ") || null, title };
  return { tone: "neutral", label: "Idle", mode: parts.join(" · ") || null, title };
}

function Metric({ value, label, tone, title }: { value: string; label: string; tone?: "warning"; title?: string }) {
  return (
    <span className="ls-metric" data-tone={tone} title={title}>
      <strong>{value}</strong>
      <span>{label}</span>
    </span>
  );
}

function StatusStrip({
  status,
  failure,
  busy,
  next,
  onControl,
}: {
  status: HistoryStatus | null;
  failure: string | null;
  busy: "run" | "stop" | null;
  next: Next;
  onControl: (action: "run" | "stop") => void;
}) {
  const [open, setOpen] = useState(false);
  const service = status?.reachable ? status.service : null;
  const head = headline(status, failure, next);
  const downloading = service !== null && (service.state === "downloading" || service.state === "stopping");
  const active = service !== null && (service.state !== "idle" || service.greeks?.state === "calculating");
  const run = lastRunOf(status);
  const shown = downloading ? service : service?.state === "idle" ? run : null;
  const items = service?.items ?? 0;
  const share = items > 0 ? Math.min((service?.done ?? 0) / items, 1) : 0;
  const current = downloading ? (service?.current ?? []) : [];
  const greeks = status?.reachable ? greeksText(service?.greeks, status.store) : null;
  const backfill = status ? backfillShort(service?.backfill, status.backfills ?? []) : null;
  const errors = run?.errors ?? [];
  const more = Math.max(errors.length, run?.failed ?? 0) - MAX_ERRORS;
  const problems = errors.length + (service?.greeks?.last_error ? 1 : 0);
  const through = status?.through ?? {};
  const waiting = status?.waiting ?? {};
  const markets = MARKETS.filter((market) => market.always || market.key in through);

  return (
    <section className="ls hs" aria-label="History status">
      <div className="ls-bar">
        <span className="ls-state" data-tone={head.tone} title={head.title || undefined}>
          <span className="ls-dot" aria-hidden="true" />
          <strong>{head.label}</strong>
          {head.mode && <span className="ls-mode">{head.mode}</span>}
        </span>
        {shown && (
          <span className="ls-metrics">
            <Metric
              value={`${formatCount(shown.done)} / ${formatCount(shown.items)}`}
              label="instruments"
              title={downloading ? "Instruments done in this download" : "Instruments done in the last download"}
            />
            <Metric value={formatCount(shown.rows)} label="candles" />
            <Metric value={formatCount(shown.requests)} label="requests" />
            <Metric value={formatCount(shown.failed)} label="failed" tone={shown.failed > 0 ? "warning" : undefined} />
            {!downloading && run && run.skipped > 0 && <Metric value={formatCount(run.skipped)} label="not reached" />}
          </span>
        )}
        {status && (
          <span className="ls-actions">
            <Button size="sm" variant="ghost" onClick={() => setOpen(!open)} aria-expanded={open}>
              {open ? "Hide details" : problems > 0 ? `Details (${problems})` : "Details"}
            </Button>
            {status.reachable &&
              (active ? (
                <Button
                  size="sm"
                  busy={busy === "stop"}
                  busyLabel="Stopping…"
                  disabled={service?.state === "stopping"}
                  onClick={() => onControl("stop")}
                >
                  Stop
                </Button>
              ) : (
                <Button
                  size="sm"
                  variant="primary"
                  busy={busy === "run"}
                  busyLabel="Starting…"
                  disabled={!status.enabled}
                  onClick={() => onControl("run")}
                >
                  Download now
                </Button>
              ))}
          </span>
        )}
      </div>
      {downloading && items > 0 && (
        <div
          className="meter hs-meter"
          role="progressbar"
          aria-label="Instruments downloaded"
          aria-valuemin={0}
          aria-valuemax={items}
          aria-valuenow={service?.done ?? 0}
        >
          <span
            className="meter-fill"
            style={{ width: `${Math.max(share * 100, (service?.done ?? 0) > 0 ? 0.5 : 0)}%` }}
          />
        </div>
      )}
      {current.length > 0 && (
        <p className="ls-note hs-now" data-tone="info" title={current.join(", ")}>
          Now: {current.join(", ")}
        </p>
      )}
      {failure && (
        <p className="ls-note" data-tone="danger">
          {failure}
        </p>
      )}
      {status && !status.reachable && (
        <p className="ls-note" data-tone="danger">
          The history service isn&apos;t answering. Downloads start again when it is back
          {next ? `; the next one is due ${formatIstMoment(next.at)}` : ""}. The stored history can still be browsed.
        </p>
      )}
      {status && !status.enabled && (
        <p className="ls-note" data-tone="warning">
          Historical downloads are off: nothing new is downloaded and the stored history stays. Turn them on in{" "}
          <SettingsLink tab="market-data">Settings → Market data</SettingsLink>.
        </p>
      )}
      {service?.message && active && (
        <p className="ls-note" data-tone="warning">
          {service.message}
        </p>
      )}
      {!active && run?.message && (
        <p className="ls-note" data-tone={run.state === "failed" ? "danger" : "warning"}>
          {run.message}
        </p>
      )}
      {service?.queued && downloading && (
        <p className="ls-note" data-tone="info">
          Another download is queued after this one.
        </p>
      )}
      {status && (
        <div className="hs-foot">
          <span className="hs-through">
            <span
              className="hs-through-label"
              title="The day every selected instrument of each market with stored candles has reached, and how many have nothing stored yet. Today's candles come from the live stream until the day is downloaded."
            >
              Data through
            </span>
            {markets.map((market) => (
              <span key={market.key} className="hs-chip" data-empty={!through[market.key] || undefined}>
                <span>{market.label}</span>
                <strong>{dayText(through[market.key])}</strong>
                {(waiting[market.key] ?? 0) > 0 && (
                  <span className="hs-waiting">+{formatCount(waiting[market.key])} to download</span>
                )}
              </span>
            ))}
          </span>
          {(greeks || backfill) && (
            <span className="ls-foot hs-steps">
              {greeks && <span title={greeks.full}>{greeks.short}</span>}
              {backfill && <span title={backfill.full}>{backfill.short}</span>}
            </span>
          )}
        </div>
      )}
      {open && status && (
        <div className="ls-details">
          {service && service.state !== "idle" && (
            <p className="ls-foot">
              Started {formatIstFull(service.started_at)}
              {reasonText(service.reason) && <> · {reasonText(service.reason)}</>}
            </p>
          )}
          <p className="ls-foot">{run ? `Last run: ${runText(run)}` : "No download has finished yet."}</p>
          {errors.length > 0 && (
            <MessageList
              errors={[]}
              warnings={[
                ...errors.slice(0, MAX_ERRORS).map((error) => `${error.symbol || error.key}: ${error.message}`),
                ...(more > 0 ? [`and ${formatCount(more)} more`] : []),
              ]}
            />
          )}
          {greeks && <p className="ls-foot">{greeks.full}</p>}
          {service?.greeks?.last_error && <Notice tone="warning">{`Greeks: ${service.greeks.last_error}`}</Notice>}
          {backfillDoing(service?.backfill) && <p className="ls-foot">{backfillDoing(service?.backfill)}</p>}
          {(status.backfills ?? []).length > 0 && (
            <ul className="live-switches">
              {(status.backfills ?? []).slice(0, 5).map((item, index) => (
                <li key={`${item.id}-${index}`}>
                  <StatusPill tone={item.state === "failed" || item.failed ? "warning" : "success"}>
                    {item.state}
                  </StatusPill>{" "}
                  {backfillText(item)}
                  {item.skipped_reasons && Object.keys(item.skipped_reasons).length > 0 && (
                    <span className="muted">
                      {" "}
                      Not fetched:{" "}
                      {Object.entries(item.skipped_reasons)
                        .map(([reason, count]) => `${formatCount(count)} × ${reason}`)
                        .join(" ")}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}

type CoverageItem = {
  key: string;
  label: string;
  title?: string;
  stored: number;
  wanted: number;
  rows: number | null;
  first: string | null;
  last: string | null;
  continuous: boolean;
};

const COVERAGE_COLUMNS: SortColumns<CoverageItem> = {
  kind: (item) => item.label,
  stored: (item) => item.stored,
  rows: (item) => item.rows || null,
  range: (item) => (item.first ? Date.parse(item.first) : null),
};

const SERIES_COLUMNS: SortColumns<ContinuousSeries> = {
  name: (item) => item.underlying,
  kind: (item) => marketLabel(item.segment),
  expiry: (item) => item.contracts.length,
  covered: (item) => (item.since ? Date.parse(item.since) : null),
  rows: (item) => seriesRows(item) || null,
};

const INSTRUMENT_COLUMNS: SortColumns<HistoryInstrument> = {
  name: (row) => row.symbol,
  kind: (row) => KIND_LABEL[row.kind] ?? row.kind,
  expiry: (row) => (row.expiry ? Date.parse(row.expiry) : null),
  covered: (row) => (row.start_day ? Date.parse(row.start_day) : null),
  rows: (row) => row.rows || null,
  source: (row) => row.source,
};

function CoveragePanel({
  status,
  series,
  next,
  onDeleted,
}: {
  status: HistoryStatus;
  series: ContinuousSeries[] | null;
  next: Next;
  onDeleted: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [deleted, setDeleted] = useState<string | null>(null);
  const store = status.store;
  const kinds = new Map((store?.kinds ?? []).map((item) => [item.kind, item]));
  const alwaysOn = (status.always_on ?? []).map((item) => item.symbol);
  const ready = (series ?? []).filter((item) => item.since);
  const since = ready.map((item) => item.since as string).sort()[0] ?? null;
  const table = useSort("history.coverage", COVERAGE_COLUMNS);
  const items = table.apply<CoverageItem>([
    ...KINDS.map(({ kind, label }) => {
      const row = kinds.get(kind);
      return {
        key: kind,
        label,
        stored: row?.stored ?? 0,
        wanted: row?.wanted ?? 0,
        rows: row?.rows ?? null,
        first: row?.first ?? null,
        last: row?.last ?? null,
        continuous: false,
      };
    }),
    ...(store?.daily && (store.daily.wanted > 0 || store.daily.stored > 0)
      ? [
          {
            key: DAILY,
            label: "Daily",
            title: "Daily bars of the selected indices and NSE stocks from 1 Jan 2023, updated with every download",
            stored: store.daily.stored,
            wanted: store.daily.wanted,
            rows: store.daily.rows,
            first: store.daily.first,
            last: store.daily.last,
            continuous: false,
          },
        ]
      : []),
    ...(series && series.length > 0
      ? [
          {
            key: CONTINUOUS,
            label: "Continuous",
            title: "Nearest, next and far futures joined into one series per underlying",
            stored: ready.length,
            wanted: series.length,
            rows: null,
            first: since,
            last: null,
            continuous: true,
          },
        ]
      : []),
  ]);

  async function removeUnwanted() {
    setDeleting(true);
    setFailure(null);
    try {
      const result: { instruments: number; rows: number; kept?: number } = await historyApi.deleteUnwanted();
      setConfirming(false);
      const kept = result.kept
        ? ` Kept ${plural(result.kept, "instrument", "instruments")} that running strategies need.`
        : "";
      setDeleted(
        `Deleted ${plural(result.instruments, "instrument", "instruments")} and ${plural(result.rows, "candle", "candles")}.${kept}`,
      );
      onDeleted();
    } catch (error) {
      setFailure(message(error, "Couldn't delete the history."));
    } finally {
      setDeleting(false);
    }
  }

  return (
    <section className="sp hs-panel" aria-labelledby="hs-coverage">
      <div className="sp-head">
        <h2 id="hs-coverage">Coverage</h2>
        {store && store.instruments > 0 && (
          <span className="sp-total">
            <strong>{formatCount(store.instruments)}</strong> instruments · <strong>{formatCount(store.rows)}</strong>{" "}
            candles · <strong>{formatBytes(store.size_bytes)}</strong> on disk
          </span>
        )}
      </div>
      {!store || store.instruments === 0 ? (
        <p className="hs-empty">
          Nothing stored yet.{" "}
          {next ? `The next download starts ${formatIstMoment(next.at)}.` : "The first download fills it."}
        </p>
      ) : (
        <div className="conn-responsive-table hs-kinds">
          <table className="data-table" aria-label="History coverage by kind">
            <thead>
              <tr>
                <SortHeader table={table} column="kind">Kind</SortHeader>
                <SortHeader
                  table={table}
                  column="stored"
                  className="num"
                  end
                  title="Instruments with downloaded days, of those kept"
                >
                  With data
                </SortHeader>
                <SortHeader table={table} column="rows" className="num" end>
                  Candles
                </SortHeader>
                <SortHeader table={table} column="range">From – to</SortHeader>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.key}>
                  <td className="cell-title" title={item.title}>
                    {item.label}
                  </td>
                  <td className="num">
                    <span className="conn-mobile-label" aria-hidden="true">
                      {item.continuous ? "Series ready" : "With data"}
                    </span>
                    {formatCount(item.stored)}
                    <span className="muted"> / {formatCount(item.wanted)}</span>
                  </td>
                  <td className="num">
                    <span className="conn-mobile-label" aria-hidden="true">
                      Candles
                    </span>
                    {item.rows ? formatCount(item.rows) : "—"}
                  </td>
                  <td>
                    <span className="conn-mobile-label" aria-hidden="true">
                      {item.continuous ? "From" : "From – to"}
                    </span>
                    {item.continuous
                      ? item.first
                        ? `${formatDate(item.first)} on`
                        : "Not available yet"
                      : range(item.first, item.last)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {alwaysOn.length > 0 && (
        <p className="sp-note hs-line" title={alwaysOn.join(", ")}>
          Always downloaded: {alwaysOn.join(", ")}
        </p>
      )}
      {failure && <Notice tone="danger">{failure}</Notice>}
      {deleted && <Notice tone="success">{deleted}</Notice>}
      {store && store.unwanted > 0 && (
        <div className="hs-unwanted">
          <span>
            {formatCount(store.unwanted)} instrument{store.unwanted === 1 ? " is" : "s are"} no longer selected; their
            history is kept.
          </span>
          {confirming ? (
            <>
              <Button size="sm" variant="ghost" onClick={() => setConfirming(false)}>
                Keep
              </Button>
              <Button
                size="sm"
                variant="danger"
                busy={deleting}
                busyLabel="Deleting…"
                onClick={() => void removeUnwanted()}
              >
                Delete
              </Button>
            </>
          ) : (
            <Button size="sm" variant="ghost" onClick={() => setConfirming(true)}>
              Delete…
            </Button>
          )}
        </div>
      )}
    </section>
  );
}

type SourceRow = {
  id: number;
  index: number | null;
  broker: string;
  label: string;
  logged_in: boolean;
  oi: boolean;
  verified: boolean;
  max_days: number;
  run: HistoryAccountRun | null;
};

function sourceMeta(row: SourceRow): string {
  const broker = BROKER_NAMES[row.broker] ?? row.broker;
  const parts = row.label.toLowerCase().includes(broker.toLowerCase()) ? [] : [broker];
  if (row.max_days) parts.push(`up to ${formatCount(row.max_days)} days per request`);
  return parts.join(" · ");
}

function SourcesPanel({ status }: { status: HistoryStatus }) {
  const [all, setAll] = useState(false);
  const service = status.reachable ? status.service : null;
  const downloading = service !== null && service.state !== "idle";
  const run = lastRunOf(status);
  const accounts = downloading ? (service?.accounts ?? []) : (run?.accounts ?? []);
  const byId = new Map(accounts.map((account) => [account.id, account]));
  const sources = status.sources ?? [];
  const known = new Set(sources.map((source) => source.account_id));
  const rows: SourceRow[] = [
    ...sources.map((source, index) => ({
      id: source.account_id,
      index: index + 1,
      broker: source.broker,
      label: source.label,
      logged_in: source.logged_in,
      oi: source.oi,
      verified: source.verified,
      max_days: source.max_days,
      run: byId.get(source.account_id) ?? null,
    })),
    ...accounts
      .filter((account) => !known.has(account.id) && account.requests > 0)
      .map((account) => ({
        id: account.id,
        index: null,
        broker: account.broker,
        label: account.label,
        logged_in: true,
        oi: true,
        verified: true,
        max_days: 0,
        run: account,
      })),
  ];
  const important = (row: SourceRow, position: number) =>
    position < SOURCES_SHOWN || !row.logged_in || Boolean(row.run?.requests) || Boolean(row.run?.disabled);
  const visible = all ? rows : rows.filter(important);
  const hidden = rows.length - visible.length;
  const runLabel = downloading
    ? "This download"
    : run
      ? `Last run ${formatIstMoment(run.finished_at ?? run.started_at)}`
      : null;

  return (
    <section className="sp hs-panel" aria-labelledby="hs-sources">
      <div className="sp-head">
        <h2 id="hs-sources">Sources</h2>
        <span className="sp-total">
          {runLabel && <>{runLabel} · </>}
          <SettingsLink tab="market-data">Change order</SettingsLink>
        </span>
      </div>
      {rows.length === 0 ? (
        <p className="hs-empty">
          No broker account to download from. Add one on the <Link href="/connections/brokers">Brokers</Link> page.
        </p>
      ) : (
        <ol className="hs-sources" aria-label="Download order">
          {visible.map((row) => (
            <li key={row.id} className="hs-src" data-off={!row.logged_in || undefined}>
              {row.index === null ? <span aria-hidden="true" /> : <span className="hs-src-index">{row.index}</span>}
              <BrokerMark broker={row.broker} size="sm" />
              <span className="hs-src-name">
                <span className="cell-title">{row.label}</span>
                <span className="hs-src-meta">
                  {row.index === null ? "Not in the download order" : sourceMeta(row)}
                  {!row.logged_in && <span className="text-warning"> · Not logged in</span>}
                  {row.run?.disabled && <span className="text-warning"> · Skipped: {row.run.disabled}</span>}
                </span>
              </span>
              <span className="tag-list">
                {!row.oi && (
                  <span className="tag tag-danger" title="This broker's history doesn't carry open interest.">
                    No OI
                  </span>
                )}
                {!row.verified && (
                  <span
                    className="tag tag-warning"
                    title="This broker's history download hasn't been checked on a real download yet."
                  >
                    Unverified
                  </span>
                )}
              </span>
              <span className="hs-src-run">
                {row.run && row.run.requests > 0 ? (
                  <>
                    <span>
                      <strong>{formatCount(row.run.rows)}</strong> candles
                    </span>
                    <span>
                      {plural(row.run.requests, "request", "requests")} ·{" "}
                      {plural(row.run.items, "instrument", "instruments")}
                    </span>
                  </>
                ) : (
                  <span className="muted">—</span>
                )}
              </span>
            </li>
          ))}
        </ol>
      )}
      <div className="hs-panel-foot">
        <p className="sp-note">
          Each instrument comes from the first logged-in account that lists it; the rest are fallbacks.
        </p>
        {(hidden > 0 || all) && rows.length > SOURCES_SHOWN && (
          <button type="button" className="link-button" onClick={() => setAll(!all)} aria-expanded={all}>
            {all ? "Show fewer" : `Show all ${formatCount(rows.length)}`}
          </button>
        )}
      </div>
    </section>
  );
}

function CandleRow({
  candle,
  expiry,
  greeks,
}: {
  candle: Candle | ContinuousCandle;
  expiry: boolean;
  greeks: boolean;
}) {
  const values = candle.greeks ?? null;
  return (
    <tr>
      <td className="mono">
        {minuteFormat.format(new Date(candle.minute))}
        {candle.live && (
          <span
            className="tag tag-neutral candle-tag"
            title="From today's live stream, not yet in the history database."
          >
            Live
          </span>
        )}
      </td>
      {expiry && <td>{"expiry" in candle && candle.expiry ? formatDate(candle.expiry) : "—"}</td>}
      <td className="num">{price(candle.open)}</td>
      <td className="num">{price(candle.high)}</td>
      <td className="num">{price(candle.low)}</td>
      <td className="num">{price(candle.close)}</td>
      <td className="num">{formatCount(candle.volume)}</td>
      <td className="num">{candle.oi === null || candle.oi === undefined ? "—" : formatCount(candle.oi)}</td>
      {greeks && (
        <>
          <td className="num">{percent(values?.iv)}</td>
          <td className="num">{decimal(values?.delta, 4)}</td>
          <td className="num">{decimal(values?.gamma, 6)}</td>
          <td className="num">{decimal(values?.theta, 2)}</td>
          <td className="num">{decimal(values?.vega, 2)}</td>
          <td className="num" title={values ? FORWARD_SOURCE[values.forward_source] : undefined}>
            {values?.forward === null || values?.forward === undefined ? "—" : price(values.forward)}
          </td>
        </>
      )}
      <td className="mono muted">{candle.source ?? "—"}</td>
    </tr>
  );
}

function CandleTable({
  candles,
  expiry = false,
  greeks = false,
}: {
  candles: (Candle | ContinuousCandle)[];
  expiry?: boolean;
  greeks?: boolean;
}) {
  const closed = [...candles].reverse();
  return (
    <div className="table-scroll hs-candles" role="region" aria-label="Historical candles" tabIndex={0}>
      <table className="data-table">
        <thead>
          <tr>
            <th scope="col">Minute (IST)</th>
            {expiry && <th scope="col">Contract expiry</th>}
            <th scope="col" className="num">
              Open
            </th>
            <th scope="col" className="num">
              High
            </th>
            <th scope="col" className="num">
              Low
            </th>
            <th scope="col" className="num">
              Close
            </th>
            <th scope="col" className="num">
              Volume
            </th>
            <th scope="col" className="num">
              OI
            </th>
            {greeks && (
              <>
                <th scope="col" className="num">
                  IV
                </th>
                <th scope="col" className="num">
                  Delta
                </th>
                <th scope="col" className="num">
                  Gamma
                </th>
                <th scope="col" className="num">
                  Theta
                </th>
                <th scope="col" className="num">
                  Vega
                </th>
                <th scope="col" className="num" title="The synthetic future the Greeks were calculated from">
                  Synthetic future
                </th>
              </>
            )}
            <th scope="col">Source</th>
          </tr>
        </thead>
        <tbody>
          {closed.map((candle) => (
            <CandleRow key={candle.minute} candle={candle} expiry={expiry} greeks={greeks} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function LimitPicker({ value, onChange }: { value: number; onChange: (value: number) => void }) {
  return (
    <select
      className="hs-select"
      aria-label="Candles to show"
      value={value}
      onChange={(event) => onChange(Number(event.target.value))}
    >
      {CANDLE_LIMITS.map((limit) => (
        <option key={limit} value={limit}>
          Last {formatCount(limit)} minutes
        </option>
      ))}
    </select>
  );
}

function DialogHead({ title, meta, children }: { title: string; meta: ReactNode; children: ReactNode }) {
  return (
    <header className="cd-head">
      <div className="cd-title">
        <h2>{title}</h2>
        <p>{meta}</p>
      </div>
      <div className="cd-actions">{children}</div>
    </header>
  );
}

function InstrumentCandles({ instrument }: { instrument: HistoryInstrument }) {
  const [limit, setLimit] = useState(CANDLE_LIMITS[0]);
  const candles = useApi<Candles>(candlesPath(instrument.key, limit));
  const data = candles.data?.key === instrument.key ? candles.data : undefined;
  const empty = data && data.candles.length === 0;
  return (
    <div className="cd">
      <DialogHead
        title={instrument.symbol}
        meta={
          <>
            {instrument.key} · {KIND_LABEL[instrument.kind] ?? instrument.kind}
            {instrument.expiry && ` · expires ${formatDate(instrument.expiry)}`}
            {data?.history_through &&
              ` · history through ${formatDate(data.history_through)}, then today's live candles`}
          </>
        }
      >
        <LimitPicker value={limit} onChange={setLimit} />
        <Button size="sm" variant="ghost" busy={candles.loading} onClick={candles.reload}>
          Refresh
        </Button>
      </DialogHead>
      {candles.error && <Notice tone="danger">{candles.error.message}</Notice>}
      {!data && !candles.error && <Skeleton lines={6} />}
      {empty && <p className="muted">No candles stored for this instrument yet.</p>}
      {data && !empty && (
        <CandleTable candles={data.candles} greeks={instrument.kind === "option"} />
      )}
    </div>
  );
}

function SeriesCandles({ series }: { series: ContinuousSeries }) {
  const [rank, setRank] = useState(1);
  const [limit, setLimit] = useState(CANDLE_LIMITS[0]);
  const candles = useApi<ContinuousCandles>(continuousCandlesPath(series, rank, limit));
  const data =
    candles.data && candles.data.underlying === series.underlying && candles.data.rank === rank
      ? candles.data
      : undefined;
  const empty = data && data.candles.length === 0;
  return (
    <div className="cd">
      <DialogHead
        title={data?.symbol ?? `${series.underlying}-${RANKS[rank - 1].label}`}
        meta={
          <>
            Continuous future · {marketLabel(series.segment)} · {sinceText(data ? data.since : series.since)}
          </>
        }
      >
        <div className="toggle-row hs-ranks" role="radiogroup" aria-label="Contract">
          {RANKS.map((item) => (
            <button
              key={item.rank}
              type="button"
              role="radio"
              className="toggle-chip"
              aria-checked={rank === item.rank}
              onClick={() => setRank(item.rank)}
            >
              {item.label}
            </button>
          ))}
        </div>
        <LimitPicker value={limit} onChange={setLimit} />
        <Button size="sm" variant="ghost" busy={candles.loading} onClick={candles.reload}>
          Refresh
        </Button>
      </DialogHead>
      <ul className="hs-contracts" aria-label="Stored futures contracts">
        {series.contracts.map((contract) => (
          <li key={`${contract.expiry}-${contract.symbol}`}>
            <strong>{contract.symbol}</strong>
            <span>
              {formatDate(contract.expiry)} · {contract.rows ? `${formatCount(contract.rows)} candles` : "no candles"}
              {contract.start_day && ` · ${range(contract.start_day, contract.end_day)}`}
              {contract.archived && " · expired, kept"}
            </span>
          </li>
        ))}
      </ul>
      {candles.error && <Notice tone="danger">{candles.error.message}</Notice>}
      {!data && !candles.error && <Skeleton lines={6} />}
      {empty && <p className="muted">No candles for this series yet.</p>}
      {data && !empty && <CandleTable candles={data.candles} expiry />}
    </div>
  );
}

type Scan = {
  id: string;
  rows: HistoryInstrument[];
  scanned: number;
  total: number;
  done: boolean;
  error: string | null;
};

function useWithCandles(query: string, kind: string, enabled: boolean, version: number): Scan | null {
  const [scan, setScan] = useState<Scan | null>(null);
  const id = `${query}|${kind}|${version}`;

  useEffect(() => {
    if (!enabled) return;
    let active = true;
    const found: HistoryInstrument[] = [];
    let offset = 0;
    let total = 0;
    async function run() {
      try {
        for (;;) {
          const page = await api<HistoryInstruments>(historyInstrumentsPath({ q: query, kind, limit: SCAN, offset }));
          if (!active) return;
          total = page.total;
          found.push(...page.instruments.filter((row) => (row.rows ?? 0) > 0));
          offset += page.instruments.length;
          const done = page.instruments.length === 0 || offset >= total || offset >= MAX_SCAN;
          setScan({ id, rows: [...found], scanned: offset, total, done, error: null });
          if (done) return;
        }
      } catch (error) {
        if (active)
          setScan({
            id,
            rows: [...found],
            scanned: offset,
            total,
            done: true,
            error: message(error, "Couldn't read the instruments."),
          });
      }
    }
    void run();
    return () => {
      active = false;
    };
  }, [id, enabled, query, kind]);

  return scan?.id === id ? scan : null;
}

function InstrumentsBrowser({
  version,
  series,
  seriesMissing,
  seriesError,
  running,
  next,
  stored,
  onReload,
}: {
  version: number;
  series: ContinuousSeries[] | null;
  seriesMissing: boolean;
  seriesError: string | null;
  running: boolean;
  next: Next;
  stored: number;
  onReload: () => void;
}) {
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState("");
  const [show, setShow] = useState("data");
  const [offset, setOffset] = useState(0);
  const [picked, setPicked] = useState<Picked | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      setQuery(text.trim());
      setOffset(0);
    }, 250);
    return () => clearTimeout(timer);
  }, [text]);

  const continuous = kind === CONTINUOUS;
  const scanning = !continuous && show === "data";
  const paged = !continuous && !scanning;
  const base = historyInstrumentsPath({ q: query, kind, wanted: show, limit: PAGE, offset });
  const list = useApi<HistoryInstruments>(paged ? (version > 0 ? `${base}&v=${version}` : base) : null);
  const scan = useWithCandles(query, kind, scanning, version);
  const seriesTable = useSort("history.instruments", SERIES_COLUMNS);
  const table = useSort("history.instruments", INSTRUMENT_COLUMNS);

  let rows: HistoryInstrument[] = [];
  let total = 0;
  let loading = false;
  let failure: string | null = null;
  let seriesRowsShown: ContinuousSeries[] = [];
  if (continuous) {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    const matching = (series ?? []).filter(
      (item) =>
        (show !== "data" || item.since) &&
        words.every((word) => `${item.underlying} ${item.segment}`.toLowerCase().includes(word)),
    );
    total = matching.length;
    seriesRowsShown = seriesTable.apply(matching).slice(offset, offset + PAGE);
    loading = series === null && !seriesError;
    failure = seriesError;
  } else if (scanning) {
    total = scan?.rows.length ?? 0;
    rows = table.apply(scan?.rows ?? []).slice(offset, offset + PAGE);
    loading = !scan || (!scan.done && rows.length < PAGE);
    failure = scan?.error ?? null;
  } else {
    rows = table.apply(list.data?.instruments ?? []);
    total = list.data?.total ?? 0;
    loading = list.loading && !list.data;
    failure = list.error?.message ?? null;
  }
  const count = continuous ? seriesRowsShown.length : rows.length;
  const settled = !loading && (continuous || !scanning || scan?.done);
  const filtered = Boolean(query || kind);

  function reset(change: () => void) {
    change();
    setOffset(0);
  }

  const summary = continuous ? (
    <>
      <strong>{formatCount(total)}</strong> {show === "data" ? "series with candles" : "series"}
    </>
  ) : scanning ? (
    scan ? (
      <>
        <strong>{formatCount(total)}</strong> with candles
        {scan.done
          ? ` of ${formatCount(scan.total)}`
          : ` · checking ${formatCount(scan.scanned)} of ${formatCount(scan.total)}…`}
      </>
    ) : (
      "Checking…"
    )
  ) : list.data ? (
    <>
      <strong>{formatCount(total)}</strong> instruments
    </>
  ) : null;

  return (
    <section className="sp hs-browser" aria-labelledby="hs-browse">
      <div className="sp-head">
        <h2 id="hs-browse">Stored instruments</h2>
        <span className="sp-total">{summary}</span>
      </div>
      <div className="hs-filters">
        <input
          id="history-search"
          type="search"
          className="hs-search"
          aria-label="Search instruments"
          placeholder={continuous ? "NIFTY, GOLDM…" : "Search NIFTY, RELIANCE, GOLDM…"}
          autoComplete="off"
          spellCheck={false}
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
        <select
          className="hs-select"
          aria-label="Kind"
          value={kind}
          onChange={(event) => reset(() => setKind(event.target.value))}
        >
          <option value="">All kinds</option>
          {KINDS.map((item) => (
            <option key={item.kind} value={item.kind}>
              {item.label}
            </option>
          ))}
          {!seriesMissing && <option value={CONTINUOUS}>Continuous futures</option>}
        </select>
        <select
          className="hs-select"
          aria-label="Show"
          value={continuous && show !== "data" ? "" : show}
          onChange={(event) => reset(() => setShow(event.target.value))}
        >
          <option value="data">With candles</option>
          <option value="">{stored > 0 && !continuous ? `Everything (${formatCount(stored)})` : "Everything"}</option>
          {!continuous && <option value="true">Selected</option>}
          {!continuous && <option value="false">Kept, no longer selected</option>}
        </select>
        <Button size="sm" variant="ghost" onClick={onReload} disabled={loading}>
          Refresh
        </Button>
      </div>
      {failure && <Notice tone="danger">{failure}</Notice>}
      {loading && count === 0 && <Skeleton lines={continuous ? 3 : 5} />}
      {settled && count === 0 && (
        <div className="hs-empty-row">
          <p className="hs-empty">
            {continuous ? (
              (series ?? []).length === 0 ? (
                <>
                  No continuous series yet. They appear for the underlyings whose futures are selected on the{" "}
                  <Link href="/connections/streams">Data streaming</Link> page, after the next download.
                </>
              ) : filtered && query ? (
                "Nothing matches."
              ) : (
                "No series has candles yet: a series starts once the third nearest contract has been downloaded."
              )
            ) : scanning && !filtered ? (
              `No instrument has candles yet${running ? "; the download is running" : next ? `; the next download starts ${formatIstMoment(next.at)}` : ""}.`
            ) : filtered ? (
              "Nothing matches."
            ) : (
              "Nothing stored yet."
            )}
          </p>
          {show === "data" && (stored > 0 || continuous) && (
            <Button size="sm" variant="ghost" onClick={() => reset(() => setShow(""))}>
              Show everything
            </Button>
          )}
        </div>
      )}
      {count > 0 && (
        <div className="table-scroll conn-responsive-table hs-list">
          <table className="data-table data-table-hover" aria-label="Stored instruments">
            <thead>
              <tr>
                <SortHeader table={table} column="name">{continuous ? "Series" : "Instrument"}</SortHeader>
                <SortHeader table={table} column="kind">{continuous ? "Market" : "Kind"}</SortHeader>
                <SortHeader table={table} column="expiry">{continuous ? "Contracts" : "Expiry"}</SortHeader>
                <SortHeader table={table} column="covered">Covered</SortHeader>
                <SortHeader table={table} column="rows" className="num" end>
                  Candles
                </SortHeader>
                {continuous ? (
                  <th scope="col">Source</th>
                ) : (
                  <SortHeader table={table} column="source">Source</SortHeader>
                )}
              </tr>
            </thead>
            <tbody>
              {continuous
                ? seriesRowsShown.map((item) => {
                    const rowsStored = seriesRows(item);
                    return (
                      <tr key={seriesId(item)} onClick={() => setPicked({ type: "series", series: item })}>
                        <td className="hs-cell-name">
                          <button type="button" className="link-button hs-pick">
                            {item.underlying} I · II · III
                          </button>
                        </td>
                        <td>
                          <span className="conn-mobile-label" aria-hidden="true">
                            Market
                          </span>
                          {marketLabel(item.segment)}
                        </td>
                        <td>
                          <span className="conn-mobile-label" aria-hidden="true">
                            Contracts
                          </span>
                          {formatCount(item.contracts.length)}
                          {item.contracts.some((contract) => contract.archived) && (
                            <span className="muted">
                              {" "}
                              ({formatCount(item.contracts.filter((contract) => contract.archived).length)} expired)
                            </span>
                          )}
                        </td>
                        <td>
                          <span className="conn-mobile-label" aria-hidden="true">
                            Covered
                          </span>
                          {sinceText(item.since)}
                        </td>
                        <td className="num">
                          <span className="conn-mobile-label" aria-hidden="true">
                            Candles
                          </span>
                          {rowsStored ? formatCount(rowsStored) : "—"}
                        </td>
                        <td className="mono muted">
                          <span className="conn-mobile-label" aria-hidden="true">
                            Source
                          </span>
                          —
                        </td>
                      </tr>
                    );
                  })
                : rows.map((row) => (
                    <tr key={row.key} onClick={() => setPicked({ type: "instrument", instrument: row })}>
                      <td className="hs-cell-name">
                        <button type="button" className="link-button hs-pick">
                          {row.symbol}
                        </button>
                        <span className="hs-key">
                          {row.key}
                          {!row.wanted && " · kept, no longer selected"}
                        </span>
                      </td>
                      <td>
                        <span className="conn-mobile-label" aria-hidden="true">
                          Kind
                        </span>
                        {KIND_LABEL[row.kind] ?? row.kind}
                      </td>
                      <td>
                        <span className="conn-mobile-label" aria-hidden="true">
                          Expiry
                        </span>
                        {row.expiry ? formatDate(row.expiry) : "—"}
                      </td>
                      <td>
                        <span className="conn-mobile-label" aria-hidden="true">
                          Covered
                        </span>
                        {range(row.start_day, row.end_day)}
                      </td>
                      <td className="num">
                        <span className="conn-mobile-label" aria-hidden="true">
                          Candles
                        </span>
                        {row.rows ? formatCount(row.rows) : "—"}
                      </td>
                      <td className="mono muted">
                        <span className="conn-mobile-label" aria-hidden="true">
                          Source
                        </span>
                        {row.source ?? "—"}
                      </td>
                    </tr>
                  ))}
            </tbody>
          </table>
        </div>
      )}
      {count > 0 && (total > PAGE || offset > 0) && (
        <div className="hs-pager">
          <span className="muted">
            {formatCount(offset + 1)}–{formatCount(offset + count)} of {formatCount(total)}
            {scanning && scan && !scan.done ? "+" : ""}
            {paged && table.sort && " · sorted within this page"}
          </span>
          <Button
            size="sm"
            variant="ghost"
            disabled={offset === 0}
            onClick={() => setOffset(Math.max(0, offset - PAGE))}
          >
            Previous
          </Button>
          <Button size="sm" variant="ghost" disabled={offset + count >= total} onClick={() => setOffset(offset + PAGE)}>
            Next
          </Button>
        </div>
      )}
      {scanning && scan?.done && scan.total > MAX_SCAN && (
        <p className="sp-note">
          Checked the first {formatCount(MAX_SCAN)} of {formatCount(scan.total)} instruments. Search or pick a kind to
          narrow it down.
        </p>
      )}
      {picked?.type === "instrument" && (
        <ConnDialog label={`Candles of ${picked.instrument.symbol}`} size="lg" onClose={() => setPicked(null)}>
          <InstrumentCandles key={picked.instrument.key} instrument={picked.instrument} />
        </ConnDialog>
      )}
      {picked?.type === "series" && (
        <ConnDialog label={`Continuous ${picked.series.underlying}`} size="lg" onClose={() => setPicked(null)}>
          <SeriesCandles key={seriesId(picked.series)} series={picked.series} />
        </ConnDialog>
      )}
    </section>
  );
}

function nextDownload(schedules: Schedules | undefined): Next {
  const jobs = (schedules?.jobs ?? []).filter((job) => job.key.startsWith("history.") && job.next_run);
  const job = jobs.sort((a, b) => Date.parse(a.next_run as string) - Date.parse(b.next_run as string))[0];
  return job ? { at: job.next_run as string, label: job.label } : null;
}

export function HistoryPage() {
  const [status, setStatus] = useState<HistoryStatus | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState<"run" | "stop" | null>(null);
  const [version, setVersion] = useState(0);
  const previous = useRef<string | null>(null);
  const schedules = useApi<Schedules>("/settings/schedules");
  const continuous = useApi<{ series: ContinuousSeries[] }>(
    version > 0 ? `/history/continuous?v=${version}` : "/history/continuous",
  );
  const next = nextDownload(schedules.data);
  const times = Object.fromEntries((schedules.data?.jobs ?? []).map((job) => [job.key, job.time]));

  async function refresh() {
    try {
      const fresh = await historyApi.status();
      const state = fresh.service?.state ?? null;
      if (previous.current && previous.current !== "idle" && state === "idle") setVersion((value) => value + 1);
      previous.current = state;
      setStatus(fresh);
      setFailure(null);
    } catch (error) {
      setFailure(message(error, "Couldn't read the history status."));
    }
  }

  useEffect(() => {
    const timer = setTimeout(() => void refresh(), 0);
    return () => clearTimeout(timer);
  }, []);
  const active = status?.service
    ? status.service.state !== "idle" || status.service.greeks?.state === "calculating"
    : false;
  usePolling(() => void refresh(), active ? 3000 : 15000);

  async function control(action: "run" | "stop") {
    setBusy(action);
    setFailure(null);
    try {
      await historyApi.control(action);
      await refresh();
    } catch (error) {
      setFailure(message(error, "The history service didn't answer."));
    } finally {
      setBusy(null);
    }
  }

  const series = continuous.data?.series ?? null;
  const seriesMissing = continuous.error?.status === 404;
  const stored = status?.store?.instruments ?? 0;

  return (
    <>
      <PageHeader
        title="Historical data"
        description={
          <>
            1-minute candles of everything you <Link href="/connections/streams">stream</Link>, kept in a local database
            and updated after each trading day: NSE and BSE at {times["history.nse_bse"] ?? "16:00"}, MCX at{" "}
            {times["history.mcx"] ?? "00:30"}.
          </>
        }
      />
      <StatusStrip
        status={status}
        failure={failure}
        busy={busy}
        next={next}
        onControl={(action) => void control(action)}
      />
      {status && (
        <div className="hs-grid">
          <CoveragePanel
            status={status}
            series={series}
            next={next}
            onDeleted={() => {
              void refresh();
              setVersion((value) => value + 1);
            }}
          />
          <SourcesPanel status={status} />
        </div>
      )}
      <InstrumentsBrowser
        version={version}
        series={series}
        seriesMissing={seriesMissing}
        seriesError={seriesMissing ? null : (continuous.error?.message ?? null)}
        running={Boolean(status?.service && status.service.state !== "idle")}
        next={next}
        stored={stored}
        onReload={() => setVersion((value) => value + 1)}
      />
    </>
  );
}
