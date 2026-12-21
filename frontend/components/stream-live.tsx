"use client";

import { useEffect, useState } from "react";

import {
  ApiError,
  api,
  type BackfillRequest,
  type BackfillRun,
  type GreeksStatus,
  type LiveCandle,
  type LiveCandles,
  type LiveInstrument,
  type StreamConnection,
  type StreamLive,
  type StreamStatus,
} from "@/lib/api";
import { formatCount, formatIstMoment } from "@/lib/format";
import { usePolling } from "@/lib/use-polling";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { BrokerMark } from "./broker-mark";
import { ConnDialog } from "./conn-dialog";
import { SortHeader } from "./sortable";
import { Button, Notice, StatusPill, type Tone } from "./ui";

const STATE: Record<StreamStatus["state"], { tone: Tone; label: string }> = {
  idle: { tone: "neutral", label: "Idle" },
  starting: { tone: "info", label: "Starting" },
  streaming: { tone: "success", label: "Streaming" },
  stopping: { tone: "info", label: "Stopping" },
  error: { tone: "danger", label: "Error" },
};

const CONNECTION: Record<string, { tone: Tone; label: string }> = {
  streaming: { tone: "success", label: "Streaming" },
  connecting: { tone: "info", label: "Connecting" },
  backoff: { tone: "warning", label: "Reconnecting" },
  no_session: { tone: "danger", label: "Not logged in" },
  stopped: { tone: "neutral", label: "Stopped" },
  idle: { tone: "neutral", label: "Idle" },
};

const minuteFormat = new Intl.DateTimeFormat("en-GB", {
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
  timeZone: "Asia/Kolkata",
});

function age(seconds: number | null): string {
  if (seconds === null) return "—";
  if (seconds < 1) return "now";
  if (seconds < 90) return `${Math.round(seconds)}s ago`;
  return `${Math.round(seconds / 60)}m ago`;
}

function price(value: number): string {
  return value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function modeText(status: StreamStatus): string {
  const until = status.manual_until ? formatIstMoment(status.manual_until) : null;
  if (status.mode === "start") return until ? `Started manually; back to the schedule at ${until}` : "Started manually";
  if (status.mode === "stop") return until ? `Stopped manually; back to the schedule at ${until}` : "Stopped manually";
  if (!status.schedule.segments.length) return "Follows the market hours of the selections' segments";
  const next = status.schedule.next_change ? formatIstMoment(status.schedule.next_change) : null;
  if (!next) return "No session ahead in the calendar";
  return status.schedule.open ? `On the schedule until ${next}` : `On the schedule; next start ${next}`;
}

function shortMode(status: StreamStatus): string {
  if (status.mode !== "auto") return status.mode === "start" ? "started manually" : "stopped manually";
  const next = status.schedule.next_change ? formatIstMoment(status.schedule.next_change) : null;
  if (!next) return "no session ahead";
  return status.schedule.open ? `until ${next}` : `starts ${next}`;
}

function queueLag(status: StreamStatus): number {
  return Object.values(status.hub.queues).reduce((most, queue) => Math.max(most, queue.oldest_ms ?? 0), 0);
}

function behind(status: StreamStatus): boolean {
  return Object.values(status.hub.queues).some((queue) => queue.behind);
}

export function backfillWindows(run: BackfillRun): string {
  const spans = Object.entries(run.windows ?? {});
  return spans
    .map(([exchange, [from, to]]) => `${exchange} ${minuteFormat.format(from)}–${minuteFormat.format(to)}`)
    .join(", ");
}

export function backfillText(run: BackfillRun): string {
  const at = run.finished_at ? formatIstMoment(run.finished_at) : "—";
  if (run.state === "failed") return `Backfill at ${at} failed: ${run.message ?? "unknown error"}`;
  const windows = backfillWindows(run);
  if (!windows) return `Backfill at ${at}: nothing missing (${run.reason}).`;
  const failed = run.failed ? `, ${formatCount(run.failed)} failed` : "";
  return (
    `Today's data backfilled at ${at} (${run.reason}): ${windows}; ${formatCount(run.done ?? 0)} instruments, ` +
    `${formatCount(run.filled ?? 0)} minutes filled, ${formatCount(run.replaced ?? 0)} replaced${failed}, ${run.seconds ?? 0} s`
  );
}

function Backfills({ runs, requests }: { runs: BackfillRun[]; requests: BackfillRequest[] }) {
  const latest = requests[0];
  const waiting =
    latest && !runs.some((run) => run.finished_at && Date.parse(run.finished_at) >= Date.parse(latest.at));
  if (!runs.length && !waiting) return null;
  return (
    <ul className="live-switches">
      {waiting && (
        <li>
          <StatusPill tone="info">Backfill</StatusPill> Asked for {formatCount(latest.keys)} instruments up to{" "}
          {minuteFormat.format(latest.to)} ({latest.reason}); waiting for the history service.
        </li>
      )}
      {runs.slice(0, 3).map((run) => (
        <li key={run.id}>
          <StatusPill tone={run.state === "failed" || run.failed ? "warning" : "success"}>Backfill</StatusPill>{" "}
          {backfillText(run)}
        </li>
      ))}
    </ul>
  );
}

const CONNECTION_COLUMNS: SortColumns<StreamConnection> = {
  name: (connection) => `${connection.label} ${connection.index}`,
  state: (connection) => (CONNECTION[connection.state] ?? { label: connection.state }).label,
  instruments: (connection) => connection.active,
  ticks: (connection) => connection.ticks_per_s,
  last: (connection) => connection.last_tick_age,
  reconnects: (connection) => connection.reconnects,
};

function Connections({ connections }: { connections: StreamConnection[] }) {
  const table = useSort("stream-connections", CONNECTION_COLUMNS);
  return (
    <div className="table-scroll conn-responsive-table conn-live-table">
      <table className="data-table" aria-label="Live connections" role="table">
        <thead role="rowgroup">
          <tr>
            <SortHeader table={table} column="name">Connection</SortHeader>
            <SortHeader table={table} column="state">State</SortHeader>
            <SortHeader table={table} column="instruments" className="num" end>
              Instruments
            </SortHeader>
            <SortHeader table={table} column="ticks" className="num" end>
              Ticks/s
            </SortHeader>
            <SortHeader table={table} column="last" className="num" end>
              Last tick
            </SortHeader>
            <SortHeader table={table} column="reconnects" className="num" end>
              Reconnects
            </SortHeader>
          </tr>
        </thead>
        <tbody role="rowgroup">
          {table.apply(connections).map((connection) => {
            const state = CONNECTION[connection.state] ?? { tone: "neutral" as Tone, label: connection.state };
            const siblings = connections
              .filter((other) => other.account_id === connection.account_id)
              .sort((a, b) => a.index - b.index);
            const ordinal = siblings.indexOf(connection) + 1;
            return (
              <tr key={connection.name} role="row">
                <td className="conn-live-heading" role="cell">
                  <span className="live-account">
                    <BrokerMark broker={connection.broker} size="sm" />
                    <span>
                      <span className="cell-title">{connection.label}</span>
                      <span className="cell-meta">
                        {siblings.length > 1 ? `Connection ${ordinal} of ${siblings.length}` : "1 connection"}
                      </span>
                    </span>
                  </span>
                </td>
                <td className="conn-live-heading" role="cell">
                  <StatusPill tone={state.tone}>{state.label}</StatusPill>
                  {connection.error && connection.state !== "streaming" && (
                    <span className="cell-meta live-error" title={connection.error}>
                      {connection.error}
                    </span>
                  )}
                </td>
                <td className="num" role="cell">
                  <span className="conn-mobile-label" aria-hidden="true">
                    Instruments
                  </span>
                  {formatCount(connection.active)} active
                  {connection.standby > 0 && (
                    <span className="cell-meta">{formatCount(connection.standby)} standby</span>
                  )}
                </td>
                <td className="num" role="cell">
                  <span className="conn-mobile-label" aria-hidden="true">
                    Ticks/s
                  </span>
                  {connection.ticks_per_s.toFixed(1)}
                </td>
                <td className="num" role="cell">
                  <span className="conn-mobile-label" aria-hidden="true">
                    Last tick
                  </span>
                  {age(connection.last_tick_age)}
                </td>
                <td className="num" role="cell">
                  <span className="conn-mobile-label" aria-hidden="true">
                    Reconnects
                  </span>
                  {formatCount(connection.reconnects)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

const FORWARD_SOURCE: Record<string, string> = {
  parity: "ATM call and put of this minute",
  alternate: "Nearest strike with both a call and a put this minute",
  carried: "Carried from the last minute that had a value",
  fallback: "No future price: strike with the closest call and put",
  future: "No call and put pair yet: the future's close",
  none: "No value yet today",
};

function decimal(value: number | null | undefined, digits: number): string {
  return value === null || value === undefined ? "—" : value.toFixed(digits);
}

function greeksText(greeks: GreeksStatus): string {
  if (greeks.state === "off") return "Greeks are switched off in Settings → Market data.";
  if (greeks.state === "no_instruments") return "Greeks: waiting for the instrument lists.";
  if (greeks.state === "warming") return "Greeks: starting the calculation engine.";
  if (greeks.state === "catching_up") return "Greeks: catching up on today's candles.";
  if (!greeks.last_minute) return "Greeks: ready; values follow each closed minute.";
  const took = greeks.timing.last_ms < 1 ? "under 1 ms" : `${greeks.timing.last_ms.toFixed(1)} ms`;
  return `Greeks: ${formatCount(greeks.timing.last_rows)} options at ${minuteFormat.format(new Date(greeks.last_minute))} in ${took}.`;
}

function CandleRow({ candle, greeks }: { candle: LiveCandle; greeks: boolean }) {
  const values = candle.greeks ?? null;
  return (
    <tr>
      <td className="mono">{minuteFormat.format(new Date(candle.minute))}</td>
      <td className="num">{price(candle.open)}</td>
      <td className="num">{price(candle.high)}</td>
      <td className="num">{price(candle.low)}</td>
      <td className="num">{price(candle.close)}</td>
      <td className="num">{formatCount(candle.volume)}</td>
      <td className="num">{candle.oi === null ? "—" : formatCount(candle.oi)}</td>
      <td className="num">{formatCount(candle.ticks)}</td>
      {greeks && (
        <>
          <td className="num">{decimal(values?.iv, 4)}</td>
          <td className="num">{decimal(values?.delta, 4)}</td>
          <td className="num">{decimal(values?.gamma, 6)}</td>
          <td className="num">{decimal(values?.theta, 2)}</td>
          <td className="num">{decimal(values?.vega, 2)}</td>
          <td className="num" title={values ? FORWARD_SOURCE[values.forward_source] : undefined}>
            {values?.forward === null || values?.forward === undefined ? "—" : price(values.forward)}
          </td>
        </>
      )}
      <td className="mono muted">{candle.source}</td>
    </tr>
  );
}

function LiveView({ running }: { running: boolean }) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<LiveInstrument[]>([]);
  const [picked, setPicked] = useState<LiveInstrument | null>(null);
  const [candles, setCandles] = useState<LiveCandles | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  useEffect(() => {
    if (!running) return;
    let active = true;
    const timer = setTimeout(() => {
      api<{ instruments: LiveInstrument[] }>(`/streams/live/instruments?q=${encodeURIComponent(query.trim())}`).then(
        (data) => active && setResults(data.instruments),
        () => active && setResults([]),
      );
    }, 200);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [query, running]);

  async function load(key: string) {
    try {
      const data = await api<LiveCandles>(`/streams/live/candles?key=${encodeURIComponent(key)}&limit=8`);
      setCandles(data);
      setFailure(null);
    } catch (error) {
      setFailure(error instanceof ApiError ? error.message : "Couldn't read the candles.");
    }
  }

  usePolling(
    () => {
      if (picked) void load(picked.key);
    },
    picked ? 1000 : null,
  );

  function pick(item: LiveInstrument) {
    setPicked(item);
    setCandles(null);
    void load(item.key);
  }

  const rows = candles ? candles.closed : [];
  const greeks = rows.some((candle) => candle.greeks);

  return (
    <div className="live-view">
      <div className="live-picker">
        <label htmlFor="live-search" className="cell-title">
          Watch an instrument
        </label>
        <input
          id="live-search"
          type="search"
          placeholder={running ? "Search the streamed instruments" : "Start streaming to pick an instrument"}
          value={query}
          disabled={!running}
          onChange={(event) => setQuery(event.target.value)}
        />
        {running && results.length > 0 && (
          <ul className="live-results">
            {results.slice(0, 12).map((item) => (
              <li key={item.key}>
                <button
                  type="button"
                  className="live-result"
                  aria-pressed={picked?.key === item.key}
                  onClick={() => pick(item)}
                >
                  <span>{item.symbol}</span>
                  <span className="cell-meta">
                    {item.key} · {item.active_label}
                    {item.on_backup ? " (backup)" : ""}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className="live-candles">
        {picked ? (
          <>
            <p className="live-candles-title">
              <span className="cell-title">{picked.symbol}</span>
              <span className="cell-meta">
                Source {picked.active_label}
                {picked.on_backup ? ` (backup: ${picked.reason})` : ""}
              </span>
            </p>
            {failure && <Notice tone="danger">{failure}</Notice>}
            {rows.length > 0 ? (
              <div className="table-scroll" role="region" aria-label="Live candles" tabIndex={0}>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Minute</th>
                      <th className="num">Open</th>
                      <th className="num">High</th>
                      <th className="num">Low</th>
                      <th className="num">Close</th>
                      <th className="num">Volume</th>
                      <th className="num">OI</th>
                      <th className="num">Trades</th>
                      {greeks && (
                        <>
                          <th className="num">IV</th>
                          <th className="num">Delta</th>
                          <th className="num">Gamma</th>
                          <th className="num">Theta</th>
                          <th className="num">Vega</th>
                          <th className="num">Synthetic future</th>
                        </>
                      )}
                      <th>Source</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((candle) => (
                      <CandleRow key={candle.minute} candle={candle} greeks={greeks} />
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              candles && (
                <p className="muted">No closed minute yet today. A candle appears when a minute with ticks ends.</p>
              )
            )}
          </>
        ) : (
          <p className="muted">Pick an instrument to watch its last closed minutes.</p>
        )}
      </div>
    </div>
  );
}

function Metric({ value, label, tone }: { value: string; label: string; tone?: "warning" }) {
  return (
    <span className="ls-metric" data-tone={tone}>
      <strong>{value}</strong>
      <span>{label}</span>
    </span>
  );
}

export function useStreamLive() {
  const [live, setLive] = useState<StreamLive | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  async function refresh() {
    try {
      setLive(await api<StreamLive>("/streams/live/status"));
      setFailure(null);
    } catch (error) {
      setFailure(error instanceof ApiError ? error.message : "Couldn't read the stream status.");
    }
  }

  useEffect(() => {
    const timer = setTimeout(() => void refresh(), 0);
    return () => clearTimeout(timer);
  }, []);
  usePolling(() => void refresh(), 2000);

  return { live, setLive, failure, setFailure };
}

export function backupLoad(status: StreamStatus, accountId: number): { active: number; standby: number } {
  return status.connections
    .filter((connection) => connection.account_id === accountId)
    .reduce(
      (sum, connection) => ({ active: sum.active + connection.active, standby: sum.standby + connection.standby }),
      { active: 0, standby: 0 },
    );
}

export function onBackupSince(status: StreamStatus, accountId: number): { instruments: number; since: string | null } {
  let instruments = 0;
  let since: string | null = null;
  for (const item of [...status.hub.switches].reverse()) {
    if (item.kind === "failover" && item.to === accountId) {
      if (instruments === 0) since = item.at;
      instruments += item.instruments;
    } else if (item.kind === "failback" && item.from === accountId) {
      instruments = Math.max(0, instruments - item.instruments);
      if (instruments === 0) since = null;
    }
  }
  const capped = Math.min(instruments, status.hub.on_backup);
  return { instruments: capped, since: capped > 0 ? since : null };
}

function ByAccount({ status }: { status: StreamStatus }) {
  const accounts = new Map<number, { label: string; broker: string; active: number; standby: number }>();
  for (const connection of status.connections) {
    const found = accounts.get(connection.account_id) ?? {
      label: connection.label,
      broker: connection.broker,
      active: 0,
      standby: 0,
    };
    found.active += connection.active;
    found.standby += connection.standby;
    accounts.set(connection.account_id, found);
  }
  if (accounts.size === 0) return null;
  return (
    <div className="ls-accounts">
      <ul aria-label="Instruments by account">
        {[...accounts.entries()].map(([id, account]) => (
          <li key={id}>
            <BrokerMark broker={account.broker} size="sm" />
            <span>{account.label}</span>
            {account.active > 0 && <strong>{formatCount(account.active)}</strong>}
            {account.active > 0 && <span className="muted">active</span>}
            {account.standby > 0 && <strong>{formatCount(account.standby)}</strong>}
            {account.standby > 0 && <span className="muted">standby</span>}
          </li>
        ))}
      </ul>
      <p className="muted">
        The stream reports accounts, not selections: an instrument in two selections streams once per account.
      </p>
    </div>
  );
}

export function LiveStrip({
  live: stream,
  issues = 0,
  onIssues,
}: {
  live: ReturnType<typeof useStreamLive>;
  issues?: number;
  onIssues?: () => void;
}) {
  const { live, setLive, failure, setFailure } = stream;
  const [busy, setBusy] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [watching, setWatching] = useState(false);

  async function control(action: "start" | "stop" | "auto") {
    setBusy(action);
    setFailure(null);
    try {
      setLive(await api<StreamLive>("/streams/live/control", { body: { action } }));
    } catch (error) {
      setFailure(error instanceof ApiError ? error.message : "The stream service didn't answer.");
    } finally {
      setBusy(null);
    }
  }

  const status = live?.status ?? null;
  const state = status ? (STATE[status.state] ?? STATE.idle) : null;
  const connections = status?.connections ?? [];
  const connected = connections.filter((connection) => connection.state === "streaming").length;
  const lag = status ? queueLag(status) / 1000 : 0;
  const problems = (status?.plan?.errors.length ?? 0) + (status?.hub.on_backup ? 1 : 0);

  return (
    <section className="ls" aria-label="Live stream">
      <div className="ls-bar" data-issues={issues > 0 || undefined}>
        <span className="ls-state" data-tone={state?.tone ?? "neutral"}>
          <span className="ls-dot" aria-hidden="true" />
          <strong>{state ? state.label : live && !live.reachable ? "Not answering" : "Checking…"}</strong>
          {status && (
            <span className="ls-mode" title={modeText(status)}>
              {shortMode(status)}
            </span>
          )}
        </span>
        {status && (
          <span className="ls-metrics">
            <Metric value={formatCount(status.hub.instruments)} label="instruments" />
            <Metric value={status.ticks_per_s.toFixed(0)} label="ticks/s" />
            <Metric
              value={`${connected}/${connections.length}`}
              label="connections"
              tone={connections.length > 0 && connected < connections.length ? "warning" : undefined}
            />
            <Metric
              value={formatCount(status.hub.on_backup)}
              label="on backup"
              tone={status.hub.on_backup ? "warning" : undefined}
            />
            <Metric value={`${lag.toFixed(1)}s`} label="lag" tone={behind(status) ? "warning" : undefined} />
            <Metric value={formatCount(status.hub.candles.closed)} label="candles" />
          </span>
        )}
        {(status || issues > 0) && (
          <span className="ls-actions">
            {issues > 0 && (
              <button type="button" className="ls-issues" onClick={onIssues} title="Show the issues and how to fix them">
                <span className="ls-issues-dot" aria-hidden="true" />
                {issues === 1 ? "1 issue" : `${formatCount(issues)} issues`}
              </button>
            )}
            {status && (
              <>
                <Button size="sm" variant="ghost" onClick={() => setOpen(!open)} aria-expanded={open}>
                  {open ? "Hide details" : problems > 0 ? `Details (${problems})` : "Details"}
                </Button>
                {status.running && (
                  <Button size="sm" variant="ghost" onClick={() => setWatching(true)}>
                    Watch
                  </Button>
                )}
                {status.mode !== "auto" && (
                  <Button size="sm" variant="ghost" busy={busy === "auto"} onClick={() => void control("auto")}>
                    Follow schedule
                  </Button>
                )}
                {status.running || status.state === "starting" ? (
                  <Button size="sm" busy={busy === "stop"} busyLabel="Stopping…" onClick={() => void control("stop")}>
                    Stop
                  </Button>
                ) : (
                  <Button
                    size="sm"
                    variant="primary"
                    busy={busy === "start"}
                    busyLabel="Starting…"
                    onClick={() => void control("start")}
                  >
                    Start
                  </Button>
                )}
              </>
            )}
          </span>
        )}
      </div>
      {(failure || status?.message) && (
        <p className="ls-note" data-tone={failure || status?.state === "error" ? "danger" : "info"}>
          {failure ?? status?.message}
        </p>
      )}
      {open && status && (
        <div className="ls-details">
          <ByAccount status={status} />
          {connections.length > 0 ? (
            <Connections connections={connections} />
          ) : (
            <p className="muted">
              {status.running
                ? "No connections."
                : "Not connected. Streaming starts 3 minutes before the first session of the day."}
            </p>
          )}
          {status.hub.switches.length > 0 && (
            <ul className="live-switches">
              {status.hub.switches.slice(0, 4).map((item) => (
                <li key={`${item.at}-${item.kind}-${item.from}`}>
                  <StatusPill tone={item.kind === "failover" ? "warning" : "info"}>
                    {item.kind === "failover" ? "Failover" : "Back"}
                  </StatusPill>{" "}
                  {formatCount(item.instruments)} from {item.from_label} to {item.to_label}: {item.reason}{" "}
                  <span className="muted">{formatIstMoment(item.at)}</span>
                </li>
              ))}
            </ul>
          )}
          {status.plan && status.plan.errors.length > 0 && (
            <Notice tone="warning" title="Plan problems">
              {status.plan.errors.slice(0, 3).join(" ")}
            </Notice>
          )}
          <Backfills runs={live?.backfills ?? []} requests={status.hub.backfills ?? []} />
          <p className="ls-foot">
            {formatCount(status.hub.candles.late)} late trades
            {live?.greeks && <> · {greeksText(live.greeks)}</>}
          </p>
        </div>
      )}
      {watching && status && (
        <ConnDialog label="Watch an instrument" onClose={() => setWatching(false)}>
          <div className="cd">
            <header className="cd-head">
              <div className="cd-title">
                <h2>Watch an instrument</h2>
                <p>The last closed minutes, as the stream writes them to Redis.</p>
              </div>
            </header>
            <LiveView running={status.running} />
          </div>
        </ConnDialog>
      )}
    </section>
  );
}
