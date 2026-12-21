"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

import {
  ApiError,
  api,
  type SelectionPreview,
  type StreamCatalog,
  type StreamPreview,
  type StreamSelection,
  type StreamSelectionInput,
  type StreamStatus,
  type StreamUniverses,
  type UnderlyingPreview,
} from "@/lib/api";
import { formatCount, formatDate, formatIstMoment } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { useSort } from "@/lib/use-sort";

import { BrokerMark } from "./broker-mark";
import { ConnDialog } from "./conn-dialog";
import { CloseIcon } from "./icons";
import { MarketDataStep, useInstrumentDownload } from "./onboarding-market-data";
import { SortHeader } from "./sortable";
import { Meter, segmentLabel } from "./stream-capacity";
import { MessageList } from "./stream-editor";
import { IssueList, type StreamIssue, issueCount, streamIssues } from "./stream-issues";
import { LiveStrip, backupLoad, onBackupSince, useStreamLive } from "./stream-live";
import { SelectionEditor } from "./stream-selection-editor";
import { ActionMenu } from "./strategy-menu";
import { Button, Card, EmptyState, Notice, PageHeader, Skeleton } from "./ui";

type Dialog = { kind: "add" } | { kind: "plan" } | { kind: "edit"; id: number; add?: string[] } | null;

function price(value: string | null): string {
  if (value === null) return "—";
  return Number(value).toLocaleString("en-IN", { maximumFractionDigits: 2 });
}

function strikeText(value: string | null): string {
  return value === null ? "—" : String(Number(value));
}

function optionText(selection: StreamSelection): string {
  const parts = [selection.kind_name];
  if (selection.include_options) {
    parts.push(selection.option_expiry.label);
    parts.push(selection.all_strikes ? "all strikes" : `ATM ±${selection.strikes}`);
  }
  if (selection.include_futures) parts.push(selection.kind === "delta_crypto" ? "perpetual" : "futures");
  return parts.join(" · ");
}

const WARNINGS_KEY = "volrix.stream-warnings";
const warningListeners = new Set<() => void>();
const hiddenThisVisit: Record<string, string[]> = {};
let warningVersion = 0;

function storedWarnings(): Record<string, string[]> {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(WARNINGS_KEY) ?? "{}");
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    return Object.fromEntries(
      Object.entries(parsed).map(([id, texts]) => [
        id,
        Array.isArray(texts) ? texts.filter((text): text is string => typeof text === "string") : [],
      ]),
    );
  } catch {
    return {};
  }
}

function subscribeWarnings(listener: () => void) {
  warningListeners.add(listener);
  window.addEventListener("storage", listener);
  return () => {
    warningListeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

function warningSnapshot(): string {
  try {
    return `${warningVersion}:${window.localStorage.getItem(WARNINGS_KEY) ?? ""}`;
  } catch {
    return `${warningVersion}:`;
  }
}

function noWarningSnapshot(): string | null {
  return null;
}

function dismissWarning(id: number, text: string) {
  const key = String(id);
  hiddenThisVisit[key] = [...(hiddenThisVisit[key] ?? []), text];
  try {
    const all = storedWarnings();
    all[key] = [...(all[key] ?? []).filter((item) => item !== text), text].slice(-10);
    window.localStorage.setItem(WARNINGS_KEY, JSON.stringify(all));
  } catch {}
  warningVersion += 1;
  warningListeners.forEach((listener) => listener());
}

function isDismissed(id: number, text: string): boolean {
  const key = String(id);
  return [...(storedWarnings()[key] ?? []), ...(hiddenThisVisit[key] ?? [])].includes(text);
}

function useDismissedCheck(): (id: number, text: string) => boolean {
  const snapshot = useSyncExternalStore(subscribeWarnings, warningSnapshot, noWarningSnapshot);
  return (id, text) => snapshot !== null && isDismissed(id, text);
}

function useWarningDismissed(id: number, text: string | null): boolean {
  const snapshot = useSyncExternalStore(subscribeWarnings, warningSnapshot, noWarningSnapshot);
  if (text === null || snapshot === null) return text === null;
  return isDismissed(id, text);
}

const clock = new Intl.DateTimeFormat("en-GB", {
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
  timeZone: "Asia/Kolkata",
});

type Tone = "warning" | undefined;

function backupLine(
  selection: StreamSelection,
  status: StreamStatus | null,
  preview: SelectionPreview | undefined,
  label: string,
): { text: string; title: string; tone: Tone } {
  const id = selection.backup_account_id as number;
  const mode = selection.hot_backup ? "hot" : "cold";
  const check = selection.enabled ? preview?.backup : undefined;
  const short =
    check && !check.ok
      ? ` Room for ${formatCount(check.spare)} of the ${formatCount(check.needed)} that would move.`
      : "";
  const how = selection.hot_backup
    ? `Hot: ${label} subscribes these instruments all day and takes over within seconds.`
    : `Cold: ${label} connects only when a primary drops, so the switch is slower.`;
  const tone: Tone = short ? "warning" : undefined;
  if (!selection.enabled || !status?.running)
    return { text: `Backup ${label} · ${mode}`, title: `${how}${short}`, tone };
  const moved = onBackupSince(status, id);
  if (moved.instruments > 0)
    return {
      text: `${formatCount(moved.instruments)} on backup ${label}${moved.since ? ` since ${clock.format(new Date(moved.since))}` : ""}`,
      title: `${formatCount(moved.instruments)} instrument${moved.instruments === 1 ? "" : "s"} moved to ${label}; they move back once the primary is healthy for a minute.`,
      tone: "warning",
    };
  if (!selection.hot_backup) return { text: `Backup ${label} · cold · connects if needed`, title: `${how}${short}`, tone };
  const load = backupLoad(status, id);
  return {
    text: `Backup ${label} · hot · standing by`,
    title: `${how} ${formatCount(load.standby)} instruments are subscribed on ${label} as standby now (for every selection it backs up).${short}`,
    tone,
  };
}

function SelectionRow({
  selection,
  preview,
  catalog,
  universeNames,
  status,
  earlier,
  issues,
  dismissed,
  onToggle,
  onDelete,
  onEdit,
  onPatch,
}: {
  selection: StreamSelection;
  preview: SelectionPreview | undefined;
  catalog: StreamCatalog;
  universeNames: Map<string, string>;
  status: StreamStatus | null;
  earlier: StreamSelection[];
  issues: StreamIssue[];
  dismissed: (id: number, text: string) => boolean;
  onToggle: () => Promise<void>;
  onDelete: () => Promise<void>;
  onEdit: () => void;
  onPatch: (target: number, body: Partial<StreamSelectionInput>) => Promise<void>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState<"toggle" | "delete" | null>(null);
  const accounts = new Map(catalog.accounts.map((account) => [account.id, account]));
  const label = (id: number) => accounts.get(id)?.label ?? `Account #${id}`;
  const backup = selection.backup_account_id ? accounts.get(selection.backup_account_id) : undefined;
  const names =
    selection.kind === "cash_equity"
      ? selection.universes.map((key) => universeNames.get(key) ?? key)
      : selection.all_underlyings
        ? ["All F&O stocks"]
        : selection.underlyings;
  const shown = names.slice(0, 4).join(", ") + (names.length > 4 ? ` +${names.length - 4}` : "");
  const covered = issues.flatMap((issue) => (issue.covers ? [issue.covers] : []));
  const problems =
    preview && selection.enabled
      ? [...preview.errors, ...preview.warnings].filter((text) => !covered.some((pattern) => pattern.test(text)))
      : [];
  const failing = Boolean(preview && preview.errors.length > 0);
  const warningText = !failing && problems.length > 0 ? problems.join("\n") : null;
  const warningDismissed = useWarningDismissed(selection.id, warningText);
  const shares =
    preview && selection.enabled
      ? [...preview.per_account].sort((a, b) => b.count - a.count)
      : selection.accounts.map((id) => ({ account_id: id, count: -1 }));
  const carrying = shares.filter((share) => share.count !== 0);
  const visible = (carrying.length > 0 ? carrying : shares).slice(0, 2);
  const hidden = shares.length - visible.length;
  const sharesTitle = shares
    .map((share) => (share.count >= 0 ? `${label(share.account_id)}: ${formatCount(share.count)}` : label(share.account_id)))
    .join("\n");
  const line = backup ? backupLine(selection, status, preview, backup.label) : null;
  const before = new Map(earlier.map((item) => [item.id, item]));
  const overlap =
    selection.enabled && preview
      ? (preview.overlaps ?? []).find((item) => item.id !== null && before.has(item.id) && item.count > 0)
      : undefined;
  const target = overlap ? before.get(overlap.id as number) : undefined;
  const overlapText =
    overlap && target && preview
      ? `${
          overlap.count >= preview.instruments
            ? `All ${formatCount(preview.instruments)} are`
            : `${formatCount(overlap.count)} of these ${formatCount(preview.instruments)} are`
        } already streamed by “${target.name}” above (${target.accounts.map(label).join(", ")}). Edit one to change accounts instead of keeping both.`
      : null;
  const overlapDismissed = useWarningDismissed(selection.id, overlapText);

  async function run(kind: "toggle" | "delete", action: () => Promise<void>) {
    setBusy(kind);
    try {
      await action();
    } finally {
      setBusy(null);
    }
  }

  return (
    <li
      className="sp-row sp-row-edit"
      data-off={!selection.enabled || undefined}
      onClick={(event) => {
        if ((event.target as HTMLElement).closest("button, a, input, select, [role='menu'], .sp-confirm, .sp-issues")) return;
        onEdit();
      }}
    >
      <div className="sp-main">
        <button type="button" className="sp-name sp-name-button" onClick={onEdit} title={`Edit ${selection.name}`}>
          {selection.name}
        </button>
        <span className="sp-meta">
          {optionText(selection)}
          {selection.name !== shown && <> · {shown}</>}
        </span>
      </div>
      <div className="sp-accounts" title={sharesTitle}>
        {visible.map((share) => {
          const account = accounts.get(share.account_id);
          return (
            <span key={share.account_id} className="sp-account">
              {account && <BrokerMark broker={account.broker} size="sm" />}
              <span className="sp-account-label">{label(share.account_id)}</span>
              {share.count >= 0 && <span className="sp-account-count">{formatCount(share.count)}</span>}
            </span>
          );
        })}
        {hidden > 0 && <span className="sp-account sp-account-more">+{hidden}</span>}
        {backup && line && (
          <span className="sp-backup-line" data-tone={line.tone} title={line.title}>
            <BrokerMark broker={backup.broker} size="sm" />
            <span>{line.text}</span>
          </span>
        )}
      </div>
      <div className="sp-count">
        {selection.enabled ? (
          preview ? (
            <>
              <strong>{formatCount(preview.instruments)}</strong>
              <span>{preview.estimated ? "≈ instruments" : "instruments"}</span>
            </>
          ) : (
            <span className="muted">—</span>
          )
        ) : (
          <span className="muted">Off</span>
        )}
      </div>
      <div className="sp-controls">
        <button
          type="button"
          role="switch"
          aria-checked={selection.enabled}
          aria-label={selection.enabled ? `Stop streaming ${selection.name}` : `Stream ${selection.name}`}
          className="switch"
          disabled={busy !== null}
          onClick={() => run("toggle", onToggle)}
        >
          <span className="switch-thumb" aria-hidden="true" />
        </button>
        <ActionMenu
          label={`More for ${selection.name}`}
          disabled={busy !== null || confirming}
          items={[
            { label: "Edit…", onSelect: onEdit },
            { label: "Remove", danger: true, onSelect: () => setConfirming(true) },
          ]}
        />
      </div>
      {failing && (
        <p className="sp-problem" data-tone="danger">
          {problems[0]}
          {problems.length > 1 && ` (+${problems.length - 1} more)`}
        </p>
      )}
      {warningText !== null && !warningDismissed && (
        <div className="sp-alert" role="status">
          <span className="sp-alert-text" title={warningText}>
            {problems[0]}
            {problems.length > 1 && ` (+${problems.length - 1} more)`}
          </span>
          <button
            type="button"
            className="sp-alert-close"
            aria-label={`Dismiss this warning for ${selection.name}`}
            title="Dismiss"
            onClick={() => dismissWarning(selection.id, warningText)}
          >
            <CloseIcon size={14} />
          </button>
        </div>
      )}
      {overlapText !== null && !overlapDismissed && (
        <div className="sp-alert" data-tone="info" role="status">
          <span className="sp-alert-text" title={overlapText}>
            {overlapText}
          </span>
          <button
            type="button"
            className="sp-alert-close"
            aria-label={`Dismiss this note for ${selection.name}`}
            title="Dismiss"
            onClick={() => dismissWarning(selection.id, overlapText)}
          >
            <CloseIcon size={14} />
          </button>
        </div>
      )}
      {issues.length > 0 && (
        <IssueList
          issues={issues}
          selectionId={selection.id}
          dismissed={dismissed}
          onDismiss={dismissWarning}
          onPatch={onPatch}
        />
      )}
      {confirming && (
        <div className="sp-confirm">
          <span>Stop streaming “{selection.name}” and remove it? Add it again with + Add markets.</span>
          <Button size="sm" variant="ghost" onClick={() => setConfirming(false)} disabled={busy !== null}>
            Keep
          </Button>
          <Button size="sm" variant="danger" busy={busy === "delete"} onClick={() => run("delete", onDelete)}>
            Remove
          </Button>
        </div>
      )}
    </li>
  );
}

const ALWAYS_ON = ["India VIX", "NIFTYBEES", "BANKBEES", "GOLDBEES", "SILVERBEES", "MON100"];

function ExtraRows({ preview, catalog }: { preview: StreamPreview | undefined; catalog: StreamCatalog }) {
  const accounts = new Map(catalog.accounts.map((account) => [account.id, account]));
  const needs = (preview?.selections ?? []).filter((s) => s.id === null && !s.draft);
  const always = preview?.always_on;
  const items = always?.instruments ?? ALWAYS_ON.map((symbol) => ({ key: symbol, symbol, account_id: undefined }));
  const missing = items.filter((item) => item.account_id === null).map((item) => item.symbol);
  return (
    <>
      {needs.map((need) => (
        <li key={need.name} className="sp-row sp-fixed">
          <div className="sp-main">
            <span className="sp-name">{need.name.replace(/^Strategies: /, "")}</span>
            <span className="sp-meta">For running strategies · underlying, futures and options ±20 strikes</span>
          </div>
          <div className="sp-accounts">
            {need.per_account.map((item) => {
              const account = accounts.get(item.account_id);
              return (
                <span key={item.account_id} className="sp-account">
                  {account && <BrokerMark broker={account.broker} size="sm" />}
                  <span>{account?.label ?? `Account #${item.account_id}`}</span>
                </span>
              );
            })}
          </div>
          <div className="sp-count">
            <strong>{formatCount(need.instruments)}</strong>
            <span>instruments</span>
          </div>
          <div className="sp-controls">
            <span className="sp-auto">Automatic</span>
          </div>
        </li>
      ))}
      <li className="sp-row sp-fixed">
        <div className="sp-main">
          <span className="sp-name">India VIX and ETFs</span>
          <span className="sp-meta">
            Always streamed and stored: {items.map((item) => item.symbol).join(", ")}
            {missing.length > 0 && <span className="text-warning"> · no account streams {missing.join(", ")}</span>}
          </span>
        </div>
        <div className="sp-accounts" />
        <div className="sp-count">
          <strong>{formatCount(items.length)}</strong>
          <span>instruments</span>
        </div>
        <div className="sp-controls">
          <span className="sp-auto">Always on</span>
        </div>
      </li>
    </>
  );
}

function Limits({
  preview,
  loading,
  status,
}: {
  preview: StreamPreview | undefined;
  loading: boolean;
  status: StreamStatus | null;
}) {
  if (!preview) return loading ? <Skeleton lines={2} /> : null;
  if (preview.accounts.length === 0) return <p className="muted">Add a broker account to plan streaming.</p>;
  return (
    <ul className="sp-limits">
      {preview.accounts.map((account) => {
        const hot = account.hot_backup ?? 0;
        const total = account.used + hot;
        const connections =
          hot > 0 && account.per_connection > 0
            ? Math.min(account.max_connections, Math.ceil(total / account.per_connection))
            : account.connections;
        const live = status?.running && account.used === 0 ? backupLoad(status, account.id).active : 0;
        const notes = [
          `${connections} of ${account.max_connections} connection${account.max_connections === 1 ? "" : "s"}`,
          ...(hot > 0 ? [`hot backup for ${formatCount(account.hot_instruments)}`] : []),
          ...(live > 0 ? [`${formatCount(live)} live on it now`] : []),
        ];
        return (
          <li key={account.id}>
            <BrokerMark broker={account.broker} size="sm" />
            <span className="sp-limit-name">
              {account.label}
              <span>{notes.join(" · ")}</span>
            </span>
            <Meter
              used={account.used}
              reserved={hot}
              capacity={account.capacity}
              label={`${account.label} capacity used`}
            />
            <span
              className="sp-limit-count"
              title={
                hot > 0
                  ? `${formatCount(account.used)} as primary and ${formatCount(hot)} held all day as hot backup`
                  : undefined
              }
            >
              <strong>{formatCount(total)}</strong> / {formatCount(account.capacity)}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function PlanDetails({ preview, catalog }: { preview: StreamPreview; catalog: StreamCatalog }) {
  const accounts = new Map(catalog.accounts.map((account) => [account.id, account]));
  const table = useSort<UnderlyingPreview, string>("stream-plan", {
    name: (row) => row.name,
    price: (row) => (row.price ? Number(row.price) : null),
    from: (row) =>
      row.quoted_by
        ? accounts.get(row.quoted_by)?.label
        : row.segment === "DELTA_FO" && row.price
          ? "Delta index (public)"
          : null,
    instruments: (row) => row.instruments,
  });
  const rows = table.apply(
    preview.selections.filter((s) => s.enabled).flatMap((s) => s.underlyings.filter((u) => u.expiries.length > 0)),
  );
  const used = preview.accounts.filter((account) => account.samples.length > 0);
  return (
    <Card
      title="Today's plan"
      description={`Resolved from the ${formatDate(preview.date)} instrument list${
        preview.live ? " and live prices" : ""
      }. When streaming starts, expiries and ATM strikes are set the same way.`}
    >
      <div className="stat-row">
        <div className="stat">
          <strong>{formatCount(preview.totals.streamed)}</strong>
          <span>streamed</span>
        </div>
        <div className="stat">
          <strong>{formatCount(preview.totals.listed)}</strong>
          <span>selected</span>
        </div>
        <div className="stat">
          <strong>{formatCount(preview.totals.deduplicated)}</strong>
          <span>deduplicated</span>
        </div>
        {preview.totals.greeks_added > 0 && (
          <div className="stat">
            <strong>{formatCount(preview.totals.greeks_added)}</strong>
            <span>added for Greeks</span>
          </div>
        )}
        {preview.totals.unassigned > 0 && (
          <div className="stat stat-danger">
            <strong>{formatCount(preview.totals.unassigned)}</strong>
            <span>don&apos;t fit</span>
          </div>
        )}
      </div>
      {preview.warnings.length > 0 && <MessageList errors={[]} warnings={preview.warnings} />}
      {rows.length > 0 && (
        <div className="table-scroll" role="region" aria-label="Underlyings in today’s plan" tabIndex={0}>
          <table className="data-table">
            <thead>
              <tr>
                <SortHeader table={table} column="name">Underlying</SortHeader>
                <SortHeader table={table} column="price" className="num" end>
                  Last price
                </SortHeader>
                <SortHeader table={table} column="from">From</SortHeader>
                <th scope="col">ATM by expiry</th>
                <SortHeader table={table} column="instruments" className="num" end>
                  Instruments
                </SortHeader>
              </tr>
            </thead>
            <tbody>
              {rows.map((row, index) => {
                const source = row.quoted_by ? accounts.get(row.quoted_by) : undefined;
                return (
                  <tr key={`${row.name}-${index}`}>
                    <td>
                      <span className="cell-title">{row.name}</span>
                      <span className="cell-meta">{segmentLabel(row.segment)}</span>
                    </td>
                    <td className="num">{price(row.price)}</td>
                    <td>
                      {source ? (
                        <span className="account-chip">
                          <BrokerMark broker={source.broker} size="sm" />
                          {source.label}
                        </span>
                      ) : row.segment === "DELTA_FO" && row.price ? (
                        <span className="account-chip">
                          <BrokerMark broker="delta" size="sm" />
                          Delta index (public)
                        </span>
                      ) : (
                        <span className="text-warning">No live price</span>
                      )}
                    </td>
                    <td>
                      <ul className="atm-list">
                        {row.expiries.map((expiry) => (
                          <li key={expiry.expiry}>
                            <span className="muted">{formatDate(expiry.expiry)}</span>{" "}
                            <strong>{strikeText(expiry.atm)}</strong>
                            {expiry.reference && row.segment === "MCX_FO" && expiry.price && (
                              <span className="muted"> (future {price(expiry.price)})</span>
                            )}
                            {(expiry.below < expiry.above || expiry.above < expiry.below) && (
                              <span className="muted">
                                {" "}
                                · {expiry.below} below, {expiry.above} above
                              </span>
                            )}
                            {expiry.estimated && <span className="text-warning"> · estimate</span>}
                          </li>
                        ))}
                        {row.perpetual && <li className="muted">Perpetual {row.perpetual}</li>}
                        {row.greeks_futures.length > 0 && (
                          <li className="muted">
                            {row.greeks_futures.length === 1 ? "Future" : "Futures"} added for Greeks:{" "}
                            {row.greeks_futures.map((expiry) => formatDate(expiry)).join(", ")}
                          </li>
                        )}
                      </ul>
                    </td>
                    <td className="num">{formatCount(row.instruments)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {used.length > 0 && (
        <div className="sample-grid">
          {used.map((account) => (
            <div key={account.id} className="sample-block">
              <p className="account-chip">
                <BrokerMark broker={account.broker} size="sm" />
                <strong>{account.label}</strong>
                <span className="muted">{formatCount(account.instruments)} instruments</span>
              </p>
              <ul className="sample-list">
                {account.samples.map((sample) => (
                  <li key={`${sample.selection}|${sample.key}`} title={`${sample.key} · ${sample.selection}`}>
                    {sample.symbol}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

export function StreamsPage() {
  const router = useRouter();
  const catalog = useApi<StreamCatalog>("/streams/catalog");
  const selections = useApi<StreamSelection[]>("/streams/selections");
  const universes = useApi<StreamUniverses>("/streams/universes");
  const instruments = useInstrumentDownload();
  const live = useStreamLive();
  const [preview, setPreview] = useState<StreamPreview | undefined>();
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [dialog, setDialog] = useState<Dialog>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const ticket = useRef(0);

  const runPreview = useCallback(async () => {
    const mine = ++ticket.current;
    setPreviewing(true);
    try {
      const result = await api<StreamPreview>("/streams/preview", { body: { quotes: true } });
      if (mine === ticket.current) {
        setPreview(result);
        setPreviewError(null);
      }
    } catch (error) {
      if (mine === ticket.current)
        setPreviewError(error instanceof ApiError ? error.message : "Couldn't plan streaming.");
    } finally {
      if (mine === ticket.current) setPreviewing(false);
    }
  }, []);

  const ready = catalog.data?.date !== null && catalog.data !== undefined;
  useEffect(() => {
    if (!ready) return;
    const timer = setTimeout(() => void runPreview(), 0);
    return () => clearTimeout(timer);
  }, [ready, runPreview]);

  const universeNames = new Map((universes.data?.items ?? []).map((item) => [item.key, item.name]));
  const byId = new Map((preview?.selections ?? []).filter((s) => s.id !== null).map((s) => [s.id as number, s]));
  const dismissed = useDismissedCheck();
  const status = live.live?.status ?? null;
  const issues = streamIssues(selections.data ?? [], preview, status);
  const issueTotal = issueCount(issues, dismissed);

  function showIssues() {
    const first = document.querySelector("[data-stream-issue]");
    if (!first) return;
    first.scrollIntoView({ behavior: "smooth", block: "center" });
    const focusable = first.querySelector<HTMLElement>("button, a");
    focusable?.focus({ preventScroll: true });
  }

  async function patch(target: number, body: Partial<StreamSelectionInput>) {
    setFailure(null);
    try {
      await api(`/streams/selections/${target}`, { method: "PATCH", body });
    } catch (error) {
      throw new Error(error instanceof ApiError ? error.message : "Couldn't change the selection.");
    }
    await changed();
  }

  async function changed() {
    selections.reload();
    catalog.reload();
    await runPreview();
  }

  async function toggle(selection: StreamSelection) {
    setFailure(null);
    try {
      await api(`/streams/selections/${selection.id}`, { method: "PATCH", body: { enabled: !selection.enabled } });
      await changed();
    } catch (error) {
      setFailure(error instanceof ApiError ? error.message : "Couldn't change the selection.");
    }
  }

  async function remove(selection: StreamSelection) {
    setFailure(null);
    try {
      await api(`/streams/selections/${selection.id}`, { method: "DELETE" });
      await changed();
    } catch (error) {
      setFailure(error instanceof ApiError ? error.message : "Couldn't delete the selection.");
    }
  }

  const noInstruments = catalog.data && catalog.data.date === null;
  const list = selections.data ?? [];
  const close = () => setDialog(null);
  const editing = dialog?.kind === "edit" ? list.find((selection) => selection.id === dialog.id) : undefined;

  return (
    <>
      <PageHeader
        title="Data streaming"
        actions={
          ready ? (
            <Button variant="primary" onClick={() => setDialog({ kind: "add" })}>
              + Add markets
            </Button>
          ) : undefined
        }
      />
      <LiveStrip live={live} issues={issueTotal} onIssues={showIssues} />
      {catalog.error && <Notice tone="danger">{catalog.error.message}</Notice>}
      {failure && <Notice tone="danger">{failure}</Notice>}
      {noInstruments && (
        <EmptyState title="No instrument lists yet" action={<Link href="/connections/brokers">Go to Brokers</Link>}>
          Streaming is planned from the day&apos;s instrument list. It downloads every morning (Settings → Schedules),
          or use Update instruments in a broker&apos;s ⋯ menu.
        </EmptyState>
      )}

      {ready && catalog.data && (
        <section className="sp" aria-labelledby="sp-what">
          <div className="sp-head">
            <h2 id="sp-what">What you stream</h2>
            <span className="sp-total">
              {preview ? (
                <>
                  <strong>{formatCount(preview.totals.streamed)}</strong> instruments today
                  {preview.live && !preview.totals.estimated ? " · live prices" : " · estimate"}
                </>
              ) : previewing ? (
                "Planning…"
              ) : null}
            </span>
          </div>
          {selections.loading && !selections.data && <Skeleton lines={4} />}
          {selections.error && <Notice tone="danger">{selections.error.message}</Notice>}
          {selections.data && list.length === 0 && (
            <div className="sp-empty">
              <p>Nothing streams yet. Pick the markets you trade; their minute history downloads in the background.</p>
              <Button variant="primary" onClick={() => setDialog({ kind: "add" })}>
                + Add markets
              </Button>
            </div>
          )}
          {selections.data && (
            <ul className="sp-list">
              {issues.general.length > 0 && (
                <li className="sp-row sp-fixed sp-general">
                  <div className="sp-main">
                    <span className="sp-name">Running stream</span>
                    <span className="sp-meta">Started {formatIstMoment(status?.started_at)}</span>
                  </div>
                  <IssueList
                    issues={issues.general}
                    dismissed={dismissed}
                    onDismiss={dismissWarning}
                    onPatch={patch}
                  />
                </li>
              )}
              {list.map((selection, index) => (
                <SelectionRow
                  key={selection.id}
                  selection={selection}
                  preview={byId.get(selection.id)}
                  catalog={catalog.data as StreamCatalog}
                  universeNames={universeNames}
                  status={status}
                  earlier={list.slice(0, index)}
                  issues={issues.bySelection.get(selection.id) ?? []}
                  dismissed={dismissed}
                  onToggle={() => toggle(selection)}
                  onDelete={() => remove(selection)}
                  onEdit={() => setDialog({ kind: "edit", id: selection.id })}
                  onPatch={patch}
                />
              ))}
              <ExtraRows preview={preview} catalog={catalog.data} />
            </ul>
          )}

          <div className="sp-head sp-head-sub">
            <h3>Streaming limits</h3>
            {preview && list.length > 0 && (
              <Button size="sm" variant="ghost" onClick={() => setDialog({ kind: "plan" })}>
                Today&apos;s plan
              </Button>
            )}
          </div>
          {previewError && <Notice tone="danger">{previewError}</Notice>}
          <Limits preview={preview} loading={previewing} status={status} />
          {preview && preview.totals.deduplicated > 0 && (
            <p className="sp-note">
              {formatCount(preview.totals.deduplicated)} overlapping instrument
              {preview.totals.deduplicated === 1 ? " is" : "s are"} streamed once per account.{" "}
              <Link href="/connections/history">Historical data</Link> shows what is stored.
            </p>
          )}
        </section>
      )}

      {dialog?.kind === "add" && (
        <ConnDialog label="Add markets" size="lg" onClose={close}>
          <MarketDataStep
            embedded
            instruments={instruments}
            active
            skip={null}
            onBack={close}
            onDone={() => {
              close();
              void changed();
            }}
            onAddAccount={(broker) => {
              router.push(`/connections/brokers?add=1&broker=${encodeURIComponent(broker)}`);
            }}
            onEdit={(id, add) => setDialog({ kind: "edit", id, add })}
          />
        </ConnDialog>
      )}
      {dialog?.kind === "edit" && catalog.data && editing && (
        <ConnDialog label={`Edit ${editing.name}`} size="lg" onClose={close}>
          <SelectionEditor
            key={`${editing.id}-${editing.updated_at}`}
            selection={editing}
            catalog={catalog.data}
            universes={universes.data?.items ?? []}
            add={dialog.add}
            before={byId.get(editing.id)}
            others={list}
            onClose={close}
            onSaved={() => {
              close();
              void changed();
            }}
          />
        </ConnDialog>
      )}
      {dialog?.kind === "plan" && preview && catalog.data && (
        <ConnDialog label="Today's plan" size="lg" onClose={close}>
          <div className="cd">
            <PlanDetails preview={preview} catalog={catalog.data} />
          </div>
        </ConnDialog>
      )}
    </>
  );
}
