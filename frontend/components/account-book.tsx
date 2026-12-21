"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type ReactNode } from "react";

import {
  api,
  toApiError,
  type AccountOrderBook,
  type AccountPositions,
  type AccountReconcile,
  type BookOrderRow,
  type BookPositionRow,
  type ReconcileLegHolding,
  type ReconcilePair,
} from "@/lib/api";
import { formatBrokerClock, formatClock, formatClockFull, formatCount, formatPrice } from "@/lib/format";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { BrokerMark } from "./broker-mark";
import { Segmented } from "./compact-ui";
import { ConnDialog } from "./conn-dialog";
import { RetryIcon } from "./icons";
import { STATUS } from "./orders";
import { SortHeader } from "./sortable";
import { Pnl } from "./strategy-badges";
import { Skeleton, StatusPill, type Tone } from "./ui";

export type BookKind = "orders" | "positions";

export type BookAccount = { id: number; label: string; broker: string | null; paper: boolean };

type Loaded<T> = { data: T | null; error: string | null; loading: boolean; refresh: () => void };

function useBook<T>(path: string | null): Loaded<T> {
  const [state, setState] = useState<{ path: string | null; data: T | null; error: string | null }>({
    path: null,
    data: null,
    error: null,
  });
  const [fresh, setFresh] = useState(0);
  useEffect(() => {
    if (path === null) return;
    let alive = true;
    const url = fresh ? `${path}${path.includes("?") ? "&" : "?"}max_age_ms=0` : path;
    api<T>(url).then(
      (data) => alive && setState({ path, data, error: null }),
      (reason: unknown) =>
        alive &&
        setState((current) => ({ path, data: current.path === path ? current.data : null, error: toApiError(reason).message })),
    );
    return () => {
      alive = false;
    };
  }, [path, fresh]);
  const refresh = useCallback(() => {
    setState((current) => ({ ...current, path: null }));
    setFresh((value) => value + 1);
  }, []);
  const current = state.path === path;
  return {
    data: state.data,
    error: current ? state.error : null,
    loading: path !== null && !current,
    refresh,
  };
}

function number(value: string | null | undefined): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function unitShort(unit: string, count: number): string {
  if (unit === "lots") return count === 1 ? "lot" : "lots";
  if (unit === "shares") return "sh";
  return "qty";
}

export function positionPnl(row: BookPositionRow): number | null {
  const total = number(row.pnl);
  if (total !== null) return total;
  const realised = number(row.realised_pnl);
  const unrealised = number(row.unrealised_pnl);
  if (realised === null && unrealised === null) return null;
  return (realised ?? 0) + (unrealised ?? 0);
}

export function instrumentName(row: { instrument: { display_name: string } | null; broker_instrument: { symbol: string | null } }): string {
  return row.instrument?.display_name ?? row.broker_instrument.symbol ?? "Unknown instrument";
}

const BOOK_STATE: Record<string, string> = {
  logged_out: "Not logged in, so the broker can't be asked.",
  expired: "The broker ended the session. Log in again.",
  unsupported: "This broker doesn't report it.",
};

function Envelope({
  state,
  error,
  said,
  children,
}: {
  state: string;
  error: string | null;
  said?: string | null;
  children: ReactNode;
}) {
  if (state !== "ok") {
    return (
      <p className="ab-note" data-tone="warn">
        {error || BOOK_STATE[state] || "Couldn't read the book."}
        {said && ` ${said}`}
      </p>
    );
  }
  return <>{children}</>;
}

type Placed = { kind: "ours" | "volrix" | "tagged" | "manual"; pair: ReconcilePair | null };

function placedOf(row: BookOrderRow, pairs: Map<string, ReconcilePair> | null): Placed {
  const pair = pairs?.get(row.order_id) ?? null;
  if (pair?.ours) return { kind: "ours", pair };
  if (pair?.kind === "tagged") return { kind: "tagged", pair };
  if (row.placed_by_volrix) return { kind: "volrix", pair };
  return { kind: "manual", pair };
}

function placedText(placed: Placed): string {
  const ours = placed.pair?.ours;
  if (placed.kind === "ours" && ours) {
    if (ours.strategy_id) return [ours.strategy_name ?? `Strategy ${ours.strategy_id}`, ours.leg].filter(Boolean).join(" · ");
    return ours.source === "manual" ? "Volrix · placed by hand" : "Volrix";
  }
  if (placed.kind === "volrix") return "Volrix";
  if (placed.kind === "tagged") return "Volrix tag, not this app's orders";
  return "Not placed by Volrix";
}

function PlacedBy({ placed }: { placed: Placed }) {
  const ours = placed.pair?.ours;
  if (placed.kind === "manual") return <span className="ab-by" data-tone="warn">Not placed by Volrix</span>;
  const label = placedText(placed);
  const title =
    placed.kind === "tagged"
      ? "Carries a Volrix tag but isn't one of this install's orders: a test order or another install on the account"
      : ours
        ? `${ours.intent_id} · ${ours.client_id}`
        : "Placed by Volrix";
  return (
    <span className="ab-by" title={title}>
      <span className="ab-tag">Volrix</span>
      {placed.kind === "ours" && ours?.strategy_id ? (
        <Link href={`/strategies/${ours.strategy_id}`}>{label}</Link>
      ) : placed.kind === "tagged" ? (
        <span className="ab-muted">other install</span>
      ) : null}
    </span>
  );
}

function orderColumns(pairs: Map<string, ReconcilePair> | null): SortColumns<BookOrderRow> {
  return {
    time: (row) => Date.parse(row.placed_at ?? ""),
    instrument: instrumentName,
    by: (row) => placedText(placedOf(row, pairs)),
    side: (row) => row.side,
    type: (row) => [row.product, row.order_type].filter(Boolean).join(" · ").toLowerCase(),
    filled: (row) => row.filled_qty,
    price: (row) => number(row.trigger_price) ?? number(row.price),
    avg: (row) => number(row.average_price),
    status: (row) => STATUS[row.status]?.label ?? row.status,
  };
}

function pairsOf(reconcile: AccountReconcile | null): Map<string, ReconcilePair> | null {
  if (!reconcile || reconcile.state !== "ok") return null;
  const out = new Map<string, ReconcilePair>();
  for (const line of reconcile.lines) {
    for (const pair of line.orders) if (pair.broker) out.set(pair.broker.order_id, pair);
  }
  return out;
}

function OrdersTable({ rows, reconcile }: { rows: BookOrderRow[]; reconcile: AccountReconcile | null }) {
  const pairs = pairsOf(reconcile);
  const table = useSort("account-book.orders", orderColumns(pairs));
  if (rows.length === 0) return <p className="ab-note">No orders today.</p>;
  const ordered = table.apply(
    [...rows].sort(
      (a, b) =>
        (Date.parse(b.placed_at ?? "") || 0) - (Date.parse(a.placed_at ?? "") || 0) ||
        String(b.order_id).localeCompare(String(a.order_id)),
    ),
  );
  return (
    <div className="ab-scroll">
      <table className="ab-table">
        <thead>
          <tr>
            <SortHeader table={table} column="time">Time</SortHeader>
            <SortHeader table={table} column="instrument">Instrument</SortHeader>
            <SortHeader table={table} column="by" title="Strategy and leg that placed it, from Volrix's own orders">
              Placed by
            </SortHeader>
            <SortHeader table={table} column="side">Side</SortHeader>
            <SortHeader table={table} column="type">Type</SortHeader>
            <SortHeader table={table} column="filled" className="ab-num" end>Filled</SortHeader>
            <SortHeader table={table} column="price" className="ab-num" end>Price</SortHeader>
            <SortHeader table={table} column="avg" className="ab-num" end>Avg</SortHeader>
            <SortHeader table={table} column="status">Status</SortHeader>
          </tr>
        </thead>
        <tbody>
          {ordered.map((row) => {
            const status = STATUS[row.status] ?? { tone: "neutral" as const, label: row.status };
            const price = row.trigger_price ? `${formatPrice(number(row.trigger_price))} trg` : row.price ? formatPrice(number(row.price)) : "mkt";
            const placed = placedOf(row, pairs);
            return (
              <tr key={row.order_id} data-status={row.status}>
                <td>
                  <time className="clock" title={formatClockFull(row.placed_at)}>
                    {formatBrokerClock(row.placed_at)}
                  </time>
                </td>
                <td>
                  <span className="ab-inst" title={`${row.broker_instrument.symbol ?? ""} · order ${row.order_id}`}>
                    {instrumentName(row)}
                  </span>
                </td>
                <td>
                  <PlacedBy placed={placed} />
                </td>
                <td>
                  <span className={row.side === "BUY" ? "lt-side lt-buy" : "lt-side lt-sell"}>{row.side === "BUY" ? "B" : "S"}</span>
                </td>
                <td className="ab-muted">
                  {[row.product, row.order_type].filter(Boolean).join(" · ").toLowerCase() || "—"}
                </td>
                <td className="ab-num">
                  {formatCount(row.filled_qty)}/{formatCount(row.quantity)}{" "}
                  <span className="ab-muted">{unitShort(row.quantity_unit, row.quantity)}</span>
                </td>
                <td className="ab-num">{price}</td>
                <td className="ab-num">{row.average_price ? formatPrice(number(row.average_price)) : "—"}</td>
                <td className="ab-status" title={[row.broker_status, row.message].filter(Boolean).join(" · ") || undefined}>
                  <StatusPill tone={status.tone}>{status.label}</StatusPill>
                  {row.message && <span className="ab-reason">{row.message}</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function side(qty: number | null, avg: string | null): string {
  if (!qty) return "—";
  return `${formatCount(qty)} @ ${formatPrice(number(avg))}`;
}

type Check = "match" | "differs" | "broker_only" | "volrix_only" | "flat" | "unit" | "unknown";

const CHECK: Record<Check, { tone: Tone; text: string; title: string; rank: number }> = {
  volrix_only: {
    tone: "danger",
    text: "Only in Volrix",
    title:
      "Volrix's open legs hold it but the broker shows no position: closed at the broker (by hand, an auto square-off or a liquidation)? If so, Mark flat on the leg.",
    rank: 0,
  },
  broker_only: {
    tone: "danger",
    text: "Only at broker",
    title: "The broker holds it but no open leg in Volrix does: placed by hand or outside Volrix.",
    rank: 1,
  },
  differs: { tone: "warning", text: "Differs", title: "The broker's net and the open legs' net differ.", rank: 2 },
  unit: { tone: "warning", text: "Check by hand", title: "The broker's quantity unit is unknown.", rank: 3 },
  unknown: { tone: "neutral", text: "Not compared", title: "Volrix's side couldn't be read.", rank: 4 },
  match: { tone: "success", text: "Matches", title: "The broker's net equals the open legs' net.", rank: 5 },
  flat: { tone: "neutral", text: "Flat", title: "Nothing open at the broker or in Volrix.", rank: 6 },
};

type PositionLine = {
  key: string;
  name: string;
  product: string | null;
  unit: string;
  rows: BookPositionRow[];
  broker: number | null;
  brokerAvg: number | null;
  bought: [number | null, string | null];
  sold: [number | null, string | null];
  ltp: number | null;
  pnl: number | null;
  currency: "INR" | "USD";
  volrix: number | null;
  volrixAvg: number | null;
  legs: ReconcileLegHolding[];
  check: Check;
};

function positionKey(row: BookPositionRow): string {
  return row.instrument?.key ?? `broker:${row.broker_instrument.exchange ?? ""}:${row.broker_instrument.symbol ?? ""}`;
}

function legNet(legs: ReconcileLegHolding[]): number {
  return legs.reduce((sum, leg) => sum + (leg.side === "buy" ? leg.lots : -leg.lots), 0);
}

function legAverage(legs: ReconcileLegHolding[], net: number): number | null {
  const side = net > 0 ? "buy" : "sell";
  let lots = 0;
  let value = 0;
  for (const leg of legs) {
    if (leg.side !== side) continue;
    const entry = number(leg.entry_avg);
    if (entry === null) return null;
    lots += leg.lots;
    value += entry * leg.lots;
  }
  return lots ? value / lots : null;
}

function checkOf(broker: number, volrix: number, legs: number, unit: string): Check {
  if (unit === "broker") return "unit";
  if (broker === volrix) return broker === 0 && legs === 0 ? "flat" : "match";
  if (volrix === 0 && legs === 0) return "broker_only";
  if (broker === 0) return "volrix_only";
  return "differs";
}

function compareLines(rows: BookPositionRow[], reconcile: AccountReconcile | null): PositionLine[] {
  const compared = reconcile !== null && reconcile.state === "ok" && reconcile.positions_compared;
  const held = new Map<string, { name: string; unit: string; currency: string; legs: ReconcileLegHolding[] }>();
  if (compared) {
    for (const line of reconcile.lines) {
      if (line.legs.length === 0) continue;
      const key = line.key.slice(0, line.key.lastIndexOf("|"));
      const slot = held.get(key) ?? { name: line.name, unit: line.quantity_unit, currency: line.currency, legs: [] };
      slot.legs.push(...line.legs);
      held.set(key, slot);
    }
  }
  const grouped = new Map<string, BookPositionRow[]>();
  for (const row of rows) grouped.set(positionKey(row), [...(grouped.get(positionKey(row)) ?? []), row]);
  const keys = [...grouped.keys(), ...[...held.keys()].filter((key) => !grouped.has(key))];
  return keys.map((key) => {
    const group = grouped.get(key) ?? [];
    const mine = held.get(key);
    const first = group[0];
    const legs = mine?.legs ?? [];
    const volrix = legNet(legs);
    const broker = group.reduce((sum, row) => sum + row.net_qty, 0);
    const unit = group.some((row) => row.quantity_unit === "broker") ? "broker" : (first?.quantity_unit ?? mine?.unit ?? "lots");
    const pnls = group.map(positionPnl);
    const sum = (pick: (row: BookPositionRow) => number | null) => {
      const values = group.map(pick).filter((value): value is number => value !== null);
      return values.length ? values.reduce((total, value) => total + value, 0) : null;
    };
    return {
      key,
      name: first ? instrumentName(first) : (mine?.name ?? key),
      product: [...new Set(group.map((row) => row.product).filter(Boolean))].join(", ").toLowerCase() || null,
      unit,
      rows: group,
      broker: first ? broker : null,
      brokerAvg: number(group.find((row) => row.net_qty !== 0)?.net_avg ?? null),
      bought: group.length === 1 ? [first.buy_qty, first.buy_avg] : [sum((row) => row.buy_qty), null],
      sold: group.length === 1 ? [first.sell_qty, first.sell_avg] : [sum((row) => row.sell_qty), null],
      ltp: number(first?.last_price ?? null),
      pnl: group.length && !pnls.some((value) => value === null) ? pnls.reduce((total: number, value) => total + (value ?? 0), 0) : null,
      currency: (first?.currency ?? mine?.currency) === "USD" ? "USD" : "INR",
      volrix: compared ? volrix : null,
      volrixAvg: volrix ? legAverage(legs, volrix) : null,
      legs,
      check: compared ? checkOf(broker, volrix, legs.length, unit) : "unknown",
    };
  });
}

const POSITION_COLUMNS: SortColumns<PositionLine> = {
  instrument: (line) => line.name,
  broker: (line) => line.broker,
  ltp: (line) => line.ltp,
  pnl: (line) => line.pnl,
  volrix: (line) => line.volrix,
  legs: (line) => line.legs.map((leg) => leg.strategy_name ?? leg.strategy_id).join(", "),
  check: (line) => CHECK[line.check].rank,
};

function signedQty(value: number): string {
  return `${value > 0 ? "+" : value < 0 ? "−" : ""}${formatCount(Math.abs(value))}`;
}

function Net({ value, unit, avg }: { value: number; unit: string; avg: number | null }) {
  return (
    <>
      <strong data-tone={value > 0 ? "long" : value < 0 ? "short" : undefined}>{signedQty(value)}</strong>{" "}
      <span className="ab-muted">{unitShort(unit, Math.abs(value))}</span>
      {value !== 0 && avg !== null && <span className="ab-sub">@ {formatPrice(avg)}</span>}
    </>
  );
}

function Legs({ legs, unit }: { legs: ReconcileLegHolding[]; unit: string }) {
  if (legs.length === 0) return <span className="ab-muted">—</span>;
  return (
    <span className="ab-legs">
      {legs.map((leg) => {
        const strategy = leg.strategy_name ?? `Strategy ${leg.strategy_id}`;
        const entry = number(leg.entry_avg);
        return (
          <Link
            key={leg.uid}
            href={`/strategies/${leg.strategy_id}`}
            title={`${strategy} · leg ${leg.leg}${leg.product ? ` · ${leg.product.toLowerCase()}` : ""}`}
          >
            {strategy} · {leg.leg}
            <span className="ab-muted">
              {" "}
              {leg.side === "buy" ? "B" : "S"} {formatCount(leg.lots)} {unitShort(unit, leg.lots)}
              {entry !== null && ` @ ${formatPrice(entry)}`}
            </span>
          </Link>
        );
      })}
    </span>
  );
}

function PositionsTable({ rows, reconcile }: { rows: BookPositionRow[]; reconcile: AccountReconcile | null }) {
  const table = useSort("account-book.positions", POSITION_COLUMNS);
  const lines = compareLines(rows, reconcile);
  if (lines.length === 0) return <p className="ab-note">No positions today, at the broker or in Volrix.</p>;
  const ordered = table.apply(
    [...lines].sort(
      (a, b) =>
        CHECK[a.check].rank - CHECK[b.check].rank ||
        Number((b.broker ?? 0) !== 0) - Number((a.broker ?? 0) !== 0) ||
        a.name.localeCompare(b.name),
    ),
  );
  return (
    <div className="ab-scroll">
      <table className="ab-table ab-positions">
        <thead>
          <tr>
            <SortHeader table={table} column="instrument">Instrument</SortHeader>
            <SortHeader table={table} column="broker" className="ab-num" end title="Net quantity the broker reports, at its average">
              Broker net
            </SortHeader>
            <SortHeader table={table} column="ltp" className="ab-num" end>LTP</SortHeader>
            <SortHeader table={table} column="pnl" className="ab-num" end>Broker P&amp;L</SortHeader>
            <SortHeader table={table} column="volrix" className="ab-num" end title="Net of Volrix's open legs in this account, at their entry average">
              Volrix net
            </SortHeader>
            <SortHeader table={table} column="legs">Held by</SortHeader>
            <SortHeader table={table} column="check">Check</SortHeader>
          </tr>
        </thead>
        <tbody>
          {ordered.map((line) => {
            const check = CHECK[line.check];
            const usdInr = line.rows.length === 1 ? line.rows[0].inr?.pnl : null;
            return (
              <tr
                key={line.key}
                data-flat={line.check === "flat" || undefined}
                data-alert={line.check === "volrix_only" || line.check === "broker_only" || undefined}
              >
                <td>
                  <span className="ab-inst" title={line.rows[0]?.broker_instrument.symbol ?? line.key}>
                    {line.name}
                  </span>
                  {line.product && <span className="ab-sub">{line.product}</span>}
                </td>
                <td
                  className="ab-num"
                  title={
                    line.rows.length
                      ? `Bought ${side(line.bought[0], line.bought[1])} · Sold ${side(line.sold[0], line.sold[1])}`
                      : undefined
                  }
                >
                  {line.broker === null ? <span className="ab-muted">no position</span> : <Net value={line.broker} unit={line.unit} avg={line.brokerAvg} />}
                </td>
                <td className="ab-num">{line.ltp === null ? "—" : formatPrice(line.ltp)}</td>
                <td className="ab-num" title={line.currency === "USD" && usdInr ? `₹${usdInr}` : undefined}>
                  {line.rows.length ? <Pnl value={line.pnl} currency={line.currency} /> : <span className="ab-muted">—</span>}
                </td>
                <td className="ab-num">
                  {line.volrix === null ? <span className="ab-muted">—</span> : <Net value={line.volrix} unit={line.unit} avg={line.volrixAvg} />}
                </td>
                <td className="ab-legs-cell">
                  <Legs legs={line.legs} unit={line.unit} />
                </td>
                <td title={check.title}>
                  <StatusPill tone={check.tone}>{check.text}</StatusPill>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function BrokerBook({
  account,
  kind,
  refreshKey,
  reconcile,
}: {
  account: BookAccount;
  kind: BookKind;
  refreshKey: number;
  reconcile: Loaded<AccountReconcile>;
}) {
  const path = `/accounts/${account.id}/${kind === "orders" ? "orderbook" : "positions"}`;
  const book = useBook<AccountOrderBook | AccountPositions>(path);
  const { refresh } = book;
  useEffect(() => {
    if (refreshKey > 0) refresh();
  }, [refreshKey, refresh]);
  return <BookBody book={book} kind={kind} reconcile={reconcile} />;
}

function compareNote(reconcile: Loaded<AccountReconcile>, data: AccountOrderBook | AccountPositions | null, kind: BookKind): string | undefined {
  const recon = reconcile.data;
  if (!recon) return reconcile.error ? `Couldn't compare with Volrix: ${reconcile.error}` : reconcile.loading ? "comparing with Volrix…" : undefined;
  if (recon.state !== "ok") return `Not compared with Volrix: ${recon.error || BOOK_STATE[recon.state] || "the broker didn't answer"}`;
  if (!data || data.state !== "ok") return undefined;
  const parts: string[] = [];
  if (kind === "positions") {
    const lines = compareLines((data as AccountPositions).positions, recon);
    const off = lines.filter((line) => CHECK[line.check].rank <= 2).length;
    parts.push(off ? `${off} ${off === 1 ? "differs" : "differ"} from Volrix` : "matches Volrix");
  } else {
    const pairs = pairsOf(recon);
    const manual = (data as AccountOrderBook).orders.filter((row) => placedOf(row, pairs).kind === "manual").length;
    const missing = recon.lines.reduce((sum, line) => sum + line.orders.filter((pair) => pair.kind === "missing").length, 0);
    if (manual) parts.push(`${manual} not placed by Volrix`);
    if (missing) parts.push(`${missing} of Volrix's orders not in the broker's book`);
  }
  if (!recon.history_covers_day && recon.history_from) parts.push(`the broker's history starts at ${formatClock(recon.history_from)}`);
  return parts.join(" · ") || undefined;
}

function BookBody({
  book,
  kind,
  reconcile,
}: {
  book: Loaded<AccountOrderBook | AccountPositions>;
  kind: BookKind;
  reconcile: Loaded<AccountReconcile>;
}) {
  const data = book.data;
  return (
    <>
      <BookMeta
        at={data?.fetched_at ?? null}
        loading={book.loading}
        error={book.error}
        count={data && data.state === "ok" ? ("orders" in data ? data.orders.length : data.positions.length) : null}
        kind={kind}
        note={compareNote(reconcile, data, kind)}
      />
      {!data ? (
        book.error ? null : <Skeleton lines={3} />
      ) : (
        <Envelope state={data.state} error={data.error} said={data.said}>
          {"orders" in data ? (
            <OrdersTable rows={data.orders} reconcile={reconcile.data} />
          ) : (
            <PositionsTable rows={(data as AccountPositions).positions} reconcile={reconcile.data} />
          )}
        </Envelope>
      )}
    </>
  );
}

function BookMeta({
  at,
  loading,
  error,
  count,
  kind,
  note,
}: {
  at: string | null;
  loading: boolean;
  error: string | null;
  count: number | null;
  kind: BookKind;
  note?: string;
}) {
  return (
    <p className="ab-meta" aria-live="polite">
      {count !== null && (
        <span>
          {formatCount(count)} {kind === "orders" ? (count === 1 ? "order" : "orders") : count === 1 ? "row" : "rows"}
        </span>
      )}
      {note && <span>{note}</span>}
      {at && <span title={formatClockFull(at)}>fetched {formatClock(at)}</span>}
      {loading && <span>refreshing…</span>}
      {error && <span className="ab-error">{error}</span>}
    </p>
  );
}

const KINDS: { value: BookKind; label: string }[] = [
  { value: "orders", label: "Orders" },
  { value: "positions", label: "Positions" },
];

export function AccountBookDialog({
  account,
  kind: initial,
  onClose,
}: {
  account: BookAccount;
  kind: BookKind;
  onClose: () => void;
}) {
  const [kind, setKind] = useState<BookKind>(initial);
  const [refreshKey, setRefreshKey] = useState(0);
  const reconcile = useBook<AccountReconcile>(`/accounts/${account.id}/reconcile`);
  const refreshReconcile = reconcile.refresh;
  useEffect(() => {
    if (refreshKey > 0) refreshReconcile();
  }, [refreshKey, refreshReconcile]);
  return (
    <ConnDialog label={`${account.label} ${kind}`} onClose={onClose} size="xl">
      <div className="ab">
        <header className="ab-head">
          <span className="ab-title">
            {account.broker ? <BrokerMark broker={account.broker} size="sm" /> : <span className="lt-acc-paper">P</span>}
            <span>
              <strong>{account.label}</strong>
              <span className="ab-muted">{account.paper ? "Simulated orders on the Paper account" : "From the broker, live"}</span>
            </span>
          </span>
          <Segmented label="Book" value={kind} options={KINDS} onChange={setKind} />
          <Link href="/positions" className="ab-link" title="Every account's positions against Volrix's legs, and today's orders side by side">
            All accounts →
          </Link>
          <button
            type="button"
            className="button button-secondary button-sm ab-refresh"
            onClick={() => setRefreshKey((value) => value + 1)}
            title={account.paper ? "Read the Paper account again" : "Ask the broker again"}
          >
            <RetryIcon size={13} /> Refresh
          </button>
        </header>
        <BrokerBook key={kind} account={account} kind={kind} refreshKey={refreshKey} reconcile={reconcile} />
      </div>
    </ConnDialog>
  );
}
