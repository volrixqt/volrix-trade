"use client";

import { useCallback, useEffect, useState } from "react";

import type { FrontendProcess, SystemFigure, SystemMachine, SystemService, SystemStatus } from "@/lib/api";
import { formatBytes as formatSmall, formatCount, formatTime } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { useNow } from "./dashboard-kit";
import { SortHeader } from "./sortable";
import { Notice, Skeleton } from "./ui";

const POLL_MS = 5_000;

const SERVICES: Record<string, { label: string; role: string }> = {
  backend: { label: "Backend", role: "API and database" },
  frontend: { label: "Frontend", role: "Web app server" },
  stream: { label: "Stream", role: "Live market data" },
  history: { label: "History", role: "Candle downloads" },
  engine: { label: "Engine", role: "Sends orders" },
  legs: { label: "Legs", role: "Stop-losses and targets" },
  strategy: { label: "Strategy", role: "Runs strategies" },
  scheduler: { label: "Scheduler", role: "Daily jobs" },
  nats: { label: "NATS", role: "Message bus" },
  redis: { label: "Redis", role: "Hot cache" },
};

const STATE_LABEL = { up: "Up", starting: "Starting", down: "Down" } as const;

const GB = 1024 ** 3;

function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined || value < 10 * GB) return formatSmall(value);
  return `${(value / GB).toFixed(value < 100 * GB ? 1 : 0)} GB`;
}

function formatUptime(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ${m % 60}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}

function formatPercent(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `${value < 10 ? value.toFixed(1) : Math.round(value)}%`;
}

function formatCores(percentOfOne: number): string {
  const cores = percentOfOne / 100;
  return `${cores < 1 ? cores.toFixed(2) : cores.toFixed(1)} ${cores === 1 ? "core" : "cores"}`;
}

function figureText(figure: SystemFigure): string {
  const value =
    figure.value === null
      ? "—"
      : figure.unit === "bytes" && typeof figure.value === "number"
        ? formatBytes(figure.value)
        : typeof figure.value === "number"
          ? formatCount(figure.value)
          : figure.value;
  if (figure.label === "state") return value;
  if (typeof figure.value === "string") return `${figure.label} ${value}`;
  return `${value} ${figure.label}`;
}

function frontendRow(process: FrontendProcess | null | undefined): SystemService {
  return {
    name: "frontend",
    state: "up",
    started_at: process?.started_at ?? null,
    uptime_s: process?.uptime_s ?? null,
    cpu_percent: process?.cpu_percent ?? null,
    rss_bytes: process?.rss_bytes ?? null,
    threads: null,
    processes: process ? 1 : null,
    restarts: null,
    measured: Boolean(process),
    python: null,
    figures: process
      ? [{ label: "mode", value: process.mode === "development" ? "dev" : process.mode, unit: null }]
      : [],
    note: process === null ? "Not measured" : null,
  };
}

function useFrontendProcess() {
  const [data, setData] = useState<FrontendProcess | null | undefined>(undefined);
  const load = useCallback(() => {
    fetch("/system/process", { cache: "no-store" })
      .then((response) => (response.ok ? (response.json() as Promise<FrontendProcess>) : null))
      .then(setData, () => setData(null));
  }, []);
  useEffect(load, [load]);
  return { data, reload: load };
}

function Live({ at, failed }: { at: string | null; failed: boolean }) {
  const now = useNow();
  const fresh = at !== null && !failed && now - new Date(at).getTime() < 20_000;
  return (
    <span className="db-live" data-live={fresh || undefined} role="status">
      <span className="db-dot" />
      {at === null ? "Loading…" : fresh ? "Live" : "Not updating"}
      {at && <span className="db-asof">as of {formatTime(at)} IST</span>}
    </span>
  );
}

type Part = { label: string; value: number; tone: "ours" | "other" };

function Meter({
  title,
  headline,
  total,
  parts,
  lines,
}: {
  title: string;
  headline: string;
  total: number;
  parts: Part[];
  lines: string[];
}) {
  return (
    <div className="sys-meter">
      <div className="sys-meter-head">
        <span className="db-label">{title}</span>
        <span className="sys-meter-value">{headline}</span>
      </div>
      <div className="sys-bar" role="img" aria-label={parts.map((part) => part.label).join(", ")}>
        {parts.map((part) => (
          <span
            key={part.label}
            className="sys-bar-part"
            data-tone={part.tone}
            style={{ width: `${total > 0 ? Math.min(100, (Math.max(part.value, 0) / total) * 100) : 0}%` }}
          />
        ))}
      </div>
      <p className="sys-meter-lines">
        {lines.map((line) => (
          <span key={line}>{line}</span>
        ))}
      </p>
    </div>
  );
}

function MachinePanel({
  machine,
  projectCpu,
  projectRss,
  dataBytes,
}: {
  machine: SystemMachine;
  projectCpu: number;
  projectRss: number;
  dataBytes: number | null;
}) {
  const cpuShare = projectCpu / machine.cpus;
  const machineCpu = machine.cpu_percent;
  const memoryOurs = Math.min(projectRss, machine.memory.used);
  const hint =
    machine.kind === "docker-vm"
      ? "Docker Desktop's Linux VM: its CPUs, memory and disk, not the whole Mac."
      : machine.kind === "host"
        ? "The server, as seen from inside the backend container."
        : null;
  const limits = [
    machine.limits.cpus !== null ? `${machine.limits.cpus} CPUs` : null,
    machine.limits.memory_bytes !== null ? formatBytes(machine.limits.memory_bytes) : null,
  ].filter(Boolean);
  return (
    <section className="db-section" aria-labelledby="sys-machine">
      <div className="sys-section-head">
        <h2 id="sys-machine" className="db-label">
          Machine <span className="sys-tag">{machine.label}</span>
        </h2>
        <p className="sys-facts">
          <span>{machine.cpus} cores</span>
          {machine.load && <span title="Load average over 1, 5 and 15 minutes">load {machine.load.join(" · ")}</span>}
          <span>up {formatUptime(machine.uptime_s)}</span>
          {limits.length > 0 && <span>backend limit {limits.join(", ")}</span>}
        </p>
      </div>
      {hint && <p className="sys-hint">{hint}</p>}
      <div className="sys-meters">
        <Meter
          title="CPU"
          headline={machineCpu === null ? "—" : `${formatPercent(machineCpu)} busy`}
          total={100}
          parts={[
            {
              label: `Volrix ${formatPercent(cpuShare)}`,
              value: Math.min(cpuShare, machineCpu ?? cpuShare),
              tone: "ours",
            },
            {
              label: "Everything else",
              value: machineCpu === null ? 0 : Math.max(machineCpu - cpuShare, 0),
              tone: "other",
            },
          ]}
          lines={[`Volrix ${formatCores(projectCpu)} (${formatPercent(cpuShare)})`, `of ${machine.cpus} cores`]}
        />
        <Meter
          title="Memory"
          headline={`${formatBytes(machine.memory.used)} of ${formatBytes(machine.memory.total)}`}
          total={machine.memory.total}
          parts={[
            { label: `Volrix ${formatBytes(memoryOurs)}`, value: memoryOurs, tone: "ours" },
            { label: "Everything else", value: machine.memory.used - memoryOurs, tone: "other" },
          ]}
          lines={[
            `Volrix ${formatBytes(projectRss)} (${formatPercent((projectRss / machine.memory.total) * 100)})`,
            `${formatBytes(machine.memory.available)} available`,
          ]}
        />
        {machine.disk && (
          <Meter
            title="Disk"
            headline={`${formatBytes(machine.disk.used)} of ${formatBytes(machine.disk.total)}`}
            total={machine.disk.total}
            parts={[
              { label: `Volrix data ${formatBytes(dataBytes)}`, value: dataBytes ?? 0, tone: "ours" },
              { label: "Everything else", value: machine.disk.used - (dataBytes ?? 0), tone: "other" },
            ]}
            lines={[
              dataBytes === null ? "Volrix data —" : `Volrix data ${formatBytes(dataBytes)}`,
              `${formatBytes(machine.disk.free)} free`,
            ]}
          />
        )}
      </div>
    </section>
  );
}

const STATE_ORDER = { up: 0, starting: 1, down: 2 } as const;

const SERVICE_COLUMNS: SortColumns<SystemService> = {
  name: (row) => SERVICES[row.name]?.label ?? row.name,
  state: (row) => STATE_ORDER[row.state],
  uptime: (row) => row.uptime_s,
  cpu: (row) => row.cpu_percent,
  memory: (row) => row.rss_bytes,
  restarts: (row) => row.restarts,
};

function ServiceTable({ rows }: { rows: SystemService[] }) {
  const table = useSort("system-services", SERVICE_COLUMNS);
  return (
    <div className="sys-table-wrap">
      <table className="sys-table">
        <thead>
          <tr>
            <SortHeader table={table} column="name">Service</SortHeader>
            <SortHeader table={table} column="state">State</SortHeader>
            <SortHeader table={table} column="uptime" className="num" end>
              Uptime
            </SortHeader>
            <SortHeader table={table} column="cpu" className="num" end title="100% is one CPU core">
              CPU
            </SortHeader>
            <SortHeader table={table} column="memory" className="num" end>
              Memory
            </SortHeader>
            <SortHeader
              table={table}
              column="restarts"
              className="num"
              end
              title="Restarts seen since the backend started"
            >
              Restarts
            </SortHeader>
            <th scope="col">Now</th>
          </tr>
        </thead>
        <tbody>
          {table.apply(rows).map((row) => {
            const meta = SERVICES[row.name] ?? { label: row.name, role: "" };
            const detail = row.figures.map(figureText).join(" · ");
            const memoryTitle = [
              row.threads !== null ? `${row.threads} threads` : null,
              row.processes !== null ? `${row.processes} ${row.processes === 1 ? "process" : "processes"}` : null,
            ]
              .filter(Boolean)
              .join(" · ");
            return (
              <tr key={row.name} data-state={row.state}>
                <th scope="row" className="sys-name">
                  <span className="sys-name-label">{meta.label}</span>
                  <span className="sys-role">{meta.role}</span>
                </th>
                <td className="sys-state">
                  <span className="sys-pill" data-state={row.state}>
                    <span className="db-dot" />
                    {STATE_LABEL[row.state]}
                  </span>
                </td>
                <td className="num" data-label="Up">
                  {formatUptime(row.uptime_s)}
                </td>
                <td className="num" data-label="CPU">
                  {formatPercent(row.cpu_percent)}
                </td>
                <td className="num" data-label="RAM" title={memoryTitle || undefined}>
                  {row.rss_bytes === null ? "—" : formatBytes(row.rss_bytes)}
                </td>
                <td className="num" data-label="Restarts">
                  {row.restarts === null ? "—" : row.restarts}
                </td>
                <td className="sys-detail">
                  {detail || <span className="db-muted">{row.note ?? "—"}</span>}
                  {detail && row.note && <span className="db-muted"> · {row.note}</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Row({ name, value, detail }: { name: string; value: string; detail?: string | null }) {
  return (
    <div className="sys-kv">
      <dt>{name}</dt>
      <dd>
        <span className="sys-kv-value">{value}</span>
        {detail && <span className="sys-kv-detail">{detail}</span>}
      </dd>
    </div>
  );
}

function StoragePanel({ data, tickFiles }: { data: SystemStatus; tickFiles: number | null }) {
  const { files, redis, jetstream } = data.storage;
  return (
    <section className="db-section" aria-labelledby="sys-storage">
      <h2 id="sys-storage" className="db-label">
        Storage
      </h2>
      <dl className="sys-list">
        <Row
          name="SQLite database"
          value={formatBytes(files?.sqlite)}
          detail={
            files && files.backup_count > 0
              ? `+ ${files.backup_count} migration ${files.backup_count === 1 ? "backup" : "backups"} ${formatBytes(files.backups)}`
              : null
          }
        />
        <Row name="History (DuckDB)" value={formatBytes(files?.history)} />
        <Row name="Instrument files" value={formatBytes(files?.instruments)} detail="30 days kept" />
        {tickFiles !== null && <Row name="Tick files" value={formatBytes(tickFiles)} />}
        {files && files.other !== null && files.other > 0 && <Row name="Other data" value={formatBytes(files.other)} />}
        <Row
          name="Redis"
          value={redis ? `${formatBytes(redis.used_bytes)} in memory` : "—"}
          detail={redis ? `${formatCount(redis.keys)} keys · peak ${formatBytes(redis.peak_bytes)}` : "Not reachable"}
        />
        <Row
          name="NATS JetStream"
          value={jetstream ? formatBytes(jetstream.bytes) : "—"}
          detail={
            jetstream
              ? `${formatCount(jetstream.messages)} messages in ${jetstream.streams.length} streams`
              : "Monitoring port not reachable"
          }
        />
      </dl>
      {jetstream && jetstream.streams.length > 0 && (
        <ul className="sys-streams" aria-label="JetStream streams">
          {jetstream.streams.map((stream) => (
            <li key={stream.name} title={`${formatCount(stream.messages)} messages · ${stream.consumers} consumers`}>
              <span className="mono">{stream.name}</span>
              <span className="db-muted">{formatBytes(stream.bytes)}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function VersionsPanel({
  data,
  frontend,
  rows,
}: {
  data: SystemStatus;
  frontend: FrontendProcess | null | undefined;
  rows: SystemService[];
}) {
  const { versions } = data;
  const pythons = [...new Set(rows.map((row) => row.python).filter((value): value is string => Boolean(value)))];
  return (
    <section className="db-section" aria-labelledby="sys-versions">
      <h2 id="sys-versions" className="db-label">
        Versions
      </h2>
      <dl className="sys-list">
        <Row
          name="Code"
          value={versions.commit ?? "unknown"}
          detail={
            versions.commit ? (versions.branch ? `branch ${versions.branch}` : "detached") : "No .git or GIT_COMMIT"
          }
        />
        <Row name="Python" value={pythons.length ? pythons.join(", ") : versions.python} />
        <Row name="Node" value={frontend?.node ?? "—"} detail={frontend ? `Next.js ${frontend.mode}` : null} />
        <Row name="NATS" value={versions.nats ?? "—"} />
        <Row name="Redis" value={versions.redis ?? "—"} />
        {data.machine && <Row name="Kernel" value={data.machine.kernel} />}
      </dl>
    </section>
  );
}

export function SystemPage() {
  const status = useApi<SystemStatus>("/system");
  const frontend = useFrontendProcess();
  usePolling(() => {
    status.reload();
    frontend.reload();
  }, POLL_MS);

  const data = status.data;
  const [backend, ...others] = data?.services ?? [];
  const rows = data ? [...(backend ? [backend] : []), frontendRow(frontend.data), ...others] : [];
  const alive = rows.filter((row) => row.state !== "down");
  const projectCpu = alive.reduce((sum, row) => sum + (row.cpu_percent ?? 0), 0);
  const projectRss = alive.reduce((sum, row) => sum + (row.rss_bytes ?? 0), 0);
  const unmeasured = alive.filter((row) => !row.measured).length;
  const files = data?.storage.files;
  const dataBytes = files
    ? [files.sqlite, files.backups, files.history, files.instruments, files.other].reduce<number>(
        (sum, value) => sum + (value ?? 0),
        0,
      )
    : null;
  const tickFiles =
    (rows.find((row) => row.name === "stream")?.figures.find((figure) => figure.label === "tick files")?.value as
      number | undefined) ?? null;

  return (
    <div className="db sys">
      <header className="db-head">
        <div>
          <h1>System</h1>
          <p className="db-date">What Volrix uses on this machine, refreshed every 5 seconds</p>
        </div>
        <div className="db-head-tools">
          <Live at={data?.at ?? null} failed={Boolean(status.error)} />
        </div>
      </header>

      {!data ? (
        status.error ? (
          <Notice tone="danger" title="Can't load the system status">
            {status.error.message}
          </Notice>
        ) : (
          <Skeleton lines={8} />
        )
      ) : (
        <>
          {status.error && (
            <Notice tone="warning" title="Showing the last numbers">
              {status.error.message}
            </Notice>
          )}
          {data.problems.map((problem) => (
            <Notice key={problem} tone="warning">
              {problem}
            </Notice>
          ))}

          {data.machine ? (
            <MachinePanel
              machine={data.machine}
              projectCpu={projectCpu}
              projectRss={projectRss}
              dataBytes={dataBytes}
            />
          ) : null}

          <section className="db-section" aria-labelledby="sys-services">
            <div className="sys-section-head">
              <h2 id="sys-services" className="db-label">
                Services
              </h2>
              <p className="sys-facts">
                <span data-tone={alive.length === rows.length ? "ok" : "warn"}>
                  {alive.length} of {rows.length} up
                </span>
                <span>CPU {formatCores(projectCpu)}</span>
                <span>RAM {formatBytes(projectRss)}</span>
                {unmeasured > 0 && <span>{unmeasured} not measured</span>}
              </p>
            </div>
            <ServiceTable rows={rows} />
          </section>

          <div className="sys-split">
            <StoragePanel data={data} tickFiles={tickFiles} />
            <VersionsPanel data={data} frontend={frontend.data} rows={rows} />
          </div>
        </>
      )}
    </div>
  );
}
