"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api, toApiError, type AccountPositions, type BookPositionRow, type LegRow } from "@/lib/api";
import { heldLots } from "@/lib/fills";
import { formatClock, formatClockFull, formatCount, formatPrice } from "@/lib/format";
import { useMonitor } from "@/lib/monitor";
import { usePolling } from "@/lib/use-polling";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { instrumentName, positionPnl } from "./account-book";
import { BrokerMark } from "./broker-mark";
import { BrokerReconcile } from "./broker-reconcile";
import { LiveBadge, Popover } from "./compact-ui";
import { RetryIcon } from "./icons";
import { SortHeader } from "./sortable";
import { Pnl } from "./strategy-badges";
import { Notice, Skeleton } from "./ui";

const POLL_MS = 30_000;

type Owner = { uid: string; strategyId: string; strategy: string; leg: string; lots: number };

type Verdict = "match" | "orphan" | "differs" | "flat" | "unit" | "closed";

type Line = {
  key: string;
  name: string;
  product: string | null;
  unit: string;
  broker: number;
  avg: number | null;
  ltp: number | null;
  pnl: number | null;
  currency: "INR" | "USD";
  strategy: number;
  owners: Owner[];
  verdict: Verdict;
};

type AccountCheck = {
  id: number;
  label: string;
  broker: string;
  brokerName: string;
  state: string;
  error: string | null;
  fetchedAt: string | null;
  lines: Line[];
  problems: number;
};

function number(value: string | null | undefined): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function strategyBook(legs: LegRow[]): Map<number, Map<string, { name: string; lots: number; owners: Owner[] }>> {
  const books = new Map<number, Map<string, { name: string; lots: number; owners: Owner[] }>>();
  for (const leg of legs) {
    if (leg.final) continue;
    for (const account of leg.accounts) {
      const held = heldLots(account);
      if (held <= 0) continue;
      const book = books.get(account.account_id) ?? new Map();
      const slot = book.get(leg.instrument) ?? { name: leg.display, lots: 0, owners: [] };
      const signed = (leg.side === "buy" ? 1 : -1) * held;
      slot.lots += signed;
      slot.owners.push({ uid: leg.uid, strategyId: leg.strategy_id, strategy: leg.strategy_name, leg: leg.name, lots: signed });
      book.set(leg.instrument, slot);
      books.set(account.account_id, book);
    }
  }
  return books;
}

function verdictOf(broker: number, strategy: number, unit: string, closedToday: boolean): Verdict {
  if (broker === strategy) return broker === 0 && closedToday ? "closed" : "match";
  if (unit === "broker") return "unit";
  if (strategy === 0) return "orphan";
  if (broker === 0) return "flat";
  return "differs";
}

function check(books: AccountPositions[], legs: LegRow[]): AccountCheck[] {
  const thinks = strategyBook(legs);
  const out: AccountCheck[] = [];
  for (const book of books) {
    const mine = thinks.get(book.account_id) ?? new Map();
    const lines: Line[] = [];
    if (book.state === "ok") {
      const grouped = new Map<string, BookPositionRow[]>();
      for (const row of book.positions) {
        const key = row.instrument?.key ?? `broker:${row.broker_instrument.symbol ?? "?"}`;
        grouped.set(key, [...(grouped.get(key) ?? []), row]);
      }
      for (const [key, rows] of grouped) {
        const first = rows[0];
        const net = rows.reduce((sum, row) => sum + row.net_qty, 0);
        const pnls = rows.map(positionPnl);
        const strategy = mine.get(key);
        const unit = rows.some((row) => row.quantity_unit === "broker") ? "broker" : first.quantity_unit;
        lines.push({
          key,
          name: instrumentName(first),
          product: [...new Set(rows.map((row) => row.product).filter(Boolean))].join(", ") || null,
          unit,
          broker: net,
          avg: number(rows.find((row) => row.net_qty !== 0)?.net_avg ?? null),
          ltp: number(first.last_price),
          pnl: pnls.some((value) => value === null) ? null : pnls.reduce((sum: number, value) => sum + (value ?? 0), 0),
          currency: first.currency === "USD" ? "USD" : "INR",
          strategy: strategy?.lots ?? 0,
          owners: strategy?.owners ?? [],
          verdict: verdictOf(net, strategy?.lots ?? 0, unit, true),
        });
      }
      for (const [key, strategy] of mine) {
        if (grouped.has(key)) continue;
        lines.push({
          key,
          name: strategy.name,
          product: null,
          unit: "lots",
          broker: 0,
          avg: null,
          ltp: null,
          pnl: null,
          currency: "INR",
          strategy: strategy.lots,
          owners: strategy.owners,
          verdict: verdictOf(0, strategy.lots, "lots", false),
        });
      }
    }
    const rank: Record<Verdict, number> = { orphan: 0, flat: 1, differs: 2, unit: 3, match: 4, closed: 5 };
    lines.sort((a, b) => rank[a.verdict] - rank[b.verdict] || a.name.localeCompare(b.name));
    const problems =
      lines.filter((line) => line.verdict === "orphan" || line.verdict === "flat" || line.verdict === "differs").length +
      (book.state !== "ok" && mine.size > 0 ? 1 : 0);
    out.push({
      id: book.account_id,
      label: book.label,
      broker: book.broker,
      brokerName: book.broker_name,
      state: book.state,
      error: book.error,
      fetchedAt: book.fetched_at,
      lines,
      problems,
    });
  }
  for (const [id, mine] of thinks) {
    if (out.some((account) => account.id === id)) continue;
    const first = legs.find((leg) => leg.accounts.some((account) => account.account_id === id));
    const label = first?.accounts.find((account) => account.account_id === id)?.label ?? `Account ${id}`;
    out.push({
      id,
      label,
      broker: first?.accounts.find((account) => account.account_id === id)?.broker ?? "",
      brokerName: "",
      state: "error",
      error: "No longer a broker account.",
      fetchedAt: null,
      lines: [],
      problems: mine.size,
    });
  }
  return out;
}

function signed(value: number): string {
  return `${value > 0 ? "+" : value < 0 ? "−" : ""}${formatCount(Math.abs(value))}`;
}

function unitText(unit: string, value: number): string {
  if (unit === "lots") return Math.abs(value) === 1 ? "lot" : "lots";
  if (unit === "shares") return "sh";
  return "qty";
}

const VERDICT: Record<Verdict, { tone: "ok" | "warn" | "danger" | "muted"; text: (line: Line) => string }> = {
  match: { tone: "ok", text: () => "Matches" },
  closed: { tone: "muted", text: () => "Closed today" },
  orphan: { tone: "danger", text: () => "Held at broker, no strategy owns it" },
  flat: { tone: "danger", text: (line) => `Strategy thinks ${signed(line.strategy)}, broker flat` },
  differs: {
    tone: "warn",
    text: (line) => `Strategy thinks ${signed(line.strategy)}, broker holds ${signed(line.broker)}`,
  },
  unit: { tone: "warn", text: () => "Broker's unit unknown: check by hand" },
};

function ExitHelp({ line, account }: { line: Line; account: AccountCheck }) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const side = line.broker > 0 ? "SELL" : "BUY";
  return (
    <>
      <button
        ref={button}
        type="button"
        className="button button-sm bp-exit"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        Exit…
      </button>
      {open && (
        <Popover anchor={button} onClose={() => setOpen(false)} label={`Exit ${line.name}`} wide>
          <div className="pop-form">
            <p className="pop-title">
              Exit {formatCount(Math.abs(line.broker))} {unitText(line.unit, line.broker)} {line.name} in {account.label}?
            </p>
            <p className="pop-meta">
              No strategy owns this position, so Volrix has no exit for it and sends nothing from here. Close it in{" "}
              {account.brokerName || account.label}&apos;s own terminal, or place a {side}{" "}
              {formatCount(Math.abs(line.broker))} {unitText(line.unit, line.broker)} market order
              {line.product ? ` (${line.product.toLowerCase()})` : ""} on the Orders page.
            </p>
            <div className="pop-actions">
              <button type="button" className="button button-ghost button-sm" onClick={() => setOpen(false)}>
                Cancel
              </button>
              <Link href="/orders" className="button button-primary button-sm">
                Open Orders
              </Link>
            </div>
          </div>
        </Popover>
      )}
    </>
  );
}

function Owners({ owners }: { owners: Owner[] }) {
  if (owners.length === 0) return <span className="bp-muted">no strategy</span>;
  return (
    <span className="bp-owners">
      {owners.map((owner) => (
        <Link key={owner.uid} href={`/strategies/${owner.strategyId}`} title={`${owner.strategy} · leg ${owner.leg}`}>
          {owner.strategy}
          <span className="bp-muted"> {signed(owner.lots)}</span>
        </Link>
      ))}
    </span>
  );
}

const VERDICT_ORDER: Record<Verdict, number> = { orphan: 0, flat: 0, differs: 1, unit: 1, match: 2, closed: 3 };

const LINE_COLUMNS: SortColumns<Line> = {
  instrument: (line) => line.name,
  broker: (line) => line.broker,
  strategies: (line) => line.strategy,
  owners: (line) => line.owners.map((owner) => owner.strategy).join(", "),
  ltp: (line) => line.ltp,
  pnl: (line) => line.pnl,
  check: (line) => VERDICT_ORDER[line.verdict],
};

function AccountCard({ account }: { account: AccountCheck }) {
  const [showClosed, setShowClosed] = useState(false);
  const table = useSort("broker-positions", LINE_COLUMNS);
  const closed = account.lines.filter((line) => line.verdict === "closed");
  const shown = table.apply(account.lines.filter((line) => line.verdict !== "closed" || showClosed));
  const ok = account.state === "ok";
  return (
    <section className="bp-account" data-problems={account.problems > 0 || undefined} aria-label={account.label}>
      <header className="bp-account-head">
        {account.broker && <BrokerMark broker={account.broker} size="sm" />}
        <span className="bp-account-name">
          <strong>{account.label}</strong>
          {account.brokerName && account.brokerName !== account.label && (
            <span className="bp-muted">{account.brokerName}</span>
          )}
        </span>
        {ok ? (
          <span className="bp-verdict" data-tone={account.problems ? "danger" : "ok"}>
            <span className="bp-dot" />
            {account.problems ? `${account.problems} to check` : "Matches"}
          </span>
        ) : (
          <span className="bp-verdict" data-tone={account.problems ? "danger" : "warn"}>
            <span className="bp-dot" />
            {account.state === "logged_out" ? "Not logged in" : "Couldn't read"}
          </span>
        )}
        {account.fetchedAt && (
          <time className="bp-muted bp-at" title={formatClockFull(account.fetchedAt)}>
            {formatClock(account.fetchedAt)}
          </time>
        )}
      </header>
      {!ok && (
        <p className="bp-note">
          {account.error || "The broker didn't answer."}
          {account.problems > 0 && " Strategies hold open legs here that can't be checked."}
        </p>
      )}
      {ok && shown.length > 0 && (
        <div className="bp-scroll">
          <table className="bp-table">
            <thead>
              <tr>
                <SortHeader table={table} column="instrument">Instrument</SortHeader>
                <SortHeader table={table} column="broker" className="bp-num" end title="Net quantity the broker reports">
                  Broker
                </SortHeader>
                <SortHeader
                  table={table}
                  column="strategies"
                  className="bp-num"
                  end
                  title="Net open quantity of the strategies' legs here"
                >
                  Strategies
                </SortHeader>
                <SortHeader table={table} column="owners">Owned by</SortHeader>
                <SortHeader table={table} column="ltp" className="bp-num" end>LTP</SortHeader>
                <SortHeader table={table} column="pnl" className="bp-num" end>Broker P&amp;L</SortHeader>
                <SortHeader table={table} column="check">Check</SortHeader>
              </tr>
            </thead>
            <tbody>
              {shown.map((line) => {
                const verdict = VERDICT[line.verdict];
                return (
                  <tr key={line.key} data-verdict={line.verdict}>
                    <td>
                      <span className="bp-inst">
                        {line.name}
                        {line.product && <span className="bp-muted">{line.product.toLowerCase()}</span>}
                      </span>
                    </td>
                    <td className="bp-num">
                      <strong>{signed(line.broker)}</strong> <span className="bp-muted">{unitText(line.unit, line.broker)}</span>
                      {line.broker !== 0 && line.avg !== null && <span className="bp-sub">@ {formatPrice(line.avg)}</span>}
                    </td>
                    <td className="bp-num">
                      <strong>{signed(line.strategy)}</strong> <span className="bp-muted">{unitText(line.unit, line.strategy)}</span>
                    </td>
                    <td>
                      <Owners owners={line.owners} />
                    </td>
                    <td className="bp-num">{line.ltp === null ? "—" : formatPrice(line.ltp)}</td>
                    <td className="bp-num">
                      <Pnl value={line.pnl} currency={line.currency} />
                    </td>
                    <td>
                      <span className="bp-check">
                        <span className="bp-verdict" data-tone={verdict.tone}>
                          <span className="bp-dot" />
                          {verdict.text(line)}
                        </span>
                        {line.verdict === "orphan" && <ExitHelp line={line} account={account} />}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {ok && closed.length > 0 && (
        <button type="button" className="bp-more" onClick={() => setShowClosed(!showClosed)}>
          {showClosed ? "Hide closed" : `${closed.length} closed today, flat on both sides`}
        </button>
      )}
    </section>
  );
}

export function BrokerPositionsPage() {
  const monitor = useMonitor();
  const [books, setBooks] = useState<AccountPositions[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [at, setAt] = useState<number | null>(null);

  const load = useCallback((fresh: boolean) => {
    setBusy(true);
    api<AccountPositions[]>(`/positions${fresh ? "?max_age_ms=0" : ""}`).then(
      (data) => {
        setBooks(data);
        setError(null);
        setAt(Date.now());
        setBusy(false);
      },
      (reason: unknown) => {
        setError(toApiError(reason).message);
        setBusy(false);
      },
    );
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => load(false), 0);
    return () => window.clearTimeout(timer);
  }, [load]);
  usePolling(() => load(false), POLL_MS);

  const legs = monitor.data?.legs;
  const accounts = useMemo(() => (books && legs ? check(books, legs) : null), [books, legs]);
  const checked = accounts?.filter((account) => account.state === "ok") ?? [];
  const problems = accounts?.reduce((sum, account) => sum + account.problems, 0) ?? 0;
  const busyAccounts = (accounts ?? []).filter(
    (account) => account.problems > 0 || account.lines.some((line) => line.verdict !== "closed"),
  );

  return (
    <>
      <header className="strat-head">
        <h1>Broker positions</h1>
        <LiveBadge />
        <button
          type="button"
          className="button button-secondary button-sm bp-refresh"
          disabled={busy}
          onClick={() => load(true)}
          title="Ask every broker again"
        >
          <RetryIcon size={13} /> Refresh
        </button>
      </header>
      <p className="bp-intro">
        What each logged-in broker account holds, next to what the strategies&apos; open legs say it holds, matched by
        instrument. The Paper account shows its simulated positions like any account.
      </p>
      {error && <Notice tone="danger">{error}</Notice>}
      {!accounts ? (
        error ? null : <Skeleton lines={4} />
      ) : (
        <>
          <p className="bp-summary" data-tone={problems ? "danger" : "ok"} role="status">
            <span className="bp-dot" />
            {problems
              ? `${problems} ${problems === 1 ? "position needs" : "positions need"} a look in ${busyAccounts.filter((account) => account.problems).length} of ${accounts.length} accounts`
              : `All ${checked.length} ${checked.length === 1 ? "account matches" : "accounts match"}`}
            {at && (
              <span className="bp-muted">
                {" "}
                · read {formatClock(new Date(at).toISOString())}
                {busy ? " · refreshing…" : ""}
              </span>
            )}
          </p>
          {busyAccounts.map((account) => (
            <AccountCard key={account.id} account={account} />
          ))}
          <BrokerReconcile />
        </>
      )}
    </>
  );
}
