"use client";

import Link from "next/link";
import { Fragment, useCallback, useEffect, useMemo, useState } from "react";

import {
  api,
  toApiError,
  type Account,
  type ApiError,
  type ChildOrder,
  type Order,
  type OrderDetail,
  type OrderEvent,
  type ModifyOutcome,
  type OrderStatus,
  type Trade,
} from "@/lib/api";
import { formatClock, formatClockFull, formatCount, formatDate, formatSegmentPrice, todayIst } from "@/lib/format";
import { parentSentAs, sentAs } from "@/lib/protection";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { BrokerMark } from "./broker-mark";
import { BrokerReason } from "./broker-reason";
import { ModifyOrderForm } from "./modify-order";
import { PlaceOrderForm } from "./place-order";
import { SortHeader } from "./sortable";
import { Button, EmptyState, Notice, PageHeader, Skeleton, StatusPill, type Tone } from "./ui";

const LIMIT = 100;
const FAST_POLL_MS = 2_000;
const SLOW_POLL_MS = 15_000;
const COLUMNS = 9;

export const STATUS: Record<OrderStatus, { tone: Tone; label: string }> = {
  PENDING: { tone: "info", label: "Pending" },
  EXECUTED: { tone: "success", label: "Executed" },
  CANCELLED: { tone: "neutral", label: "Cancelled" },
  REJECTED: { tone: "danger", label: "Rejected" },
};

const UNKNOWN_STATUS = { tone: "neutral" as Tone, label: "Unknown" };

const MODIFY: Record<ModifyOutcome, { tone: Tone; label: string }> = {
  REQUESTED: { tone: "info", label: "Requested" },
  QUEUED: { tone: "info", label: "Queued" },
  MODIFIED: { tone: "success", label: "Modified" },
  CONFIRMED: { tone: "success", label: "Confirmed" },
  REJECTED: { tone: "danger", label: "Rejected" },
  NOT_CONFIRMED: { tone: "danger", label: "Not confirmed" },
  SKIPPED: { tone: "neutral", label: "Skipped" },
  PARTIAL: { tone: "warning", label: "Partly applied" },
};

function statusOf(value: string | null) {
  return value && value in STATUS ? STATUS[value as OrderStatus] : null;
}

function executed(filled: number, quantity: number, unit: Order["quantity_unit"]): string {
  return `${formatCount(filled)} of ${quantityWithUnit(quantity, unit)} executed`;
}

function modifyOf(value: string | null) {
  return value && value in MODIFY ? MODIFY[value as ModifyOutcome] : { tone: "neutral" as Tone, label: value ?? "—" };
}

const ORDER_TYPE: Record<Order["order_type"], string> = {
  MARKET: "Market",
  LIMIT: "Limit",
  SL: "Stop-loss",
  SL_M: "SL-market",
};

const PRODUCT: Record<Order["product"], string> = {
  INTRADAY: "Intraday",
  DELIVERY: "Delivery",
  CARRYFORWARD: "Carry forward",
  MTF: "MTF",
};

export function quantityWithUnit(quantity: number, unit: Order["quantity_unit"]): string {
  const singular = unit === "lots" ? "lot" : "share";
  return `${formatCount(quantity)} ${quantity === 1 ? singular : unit}`;
}

function decimal(value: string | null): number | null {
  return value === null || value === "" ? null : Number(value);
}

const CHILD_SORT: SortColumns<ChildOrder> = {
  seq: (child) => child.seq,
  client: (child) => child.client_id,
  broker: (child) => child.broker_order_id,
  exchange: (child) => child.exchange_order_id,
  status: (child) => (statusOf(child.status) ?? UNKNOWN_STATUS).label,
  executed: (child) => child.filled_qty,
  avg: (child) => decimal(child.average_price),
  reason: (child) => child.reason,
};

type OrderColumn = "instrument" | "time" | "account" | "side" | "executed" | "avg" | "status" | "source";

type ListState = { path: string; data?: Order[]; error?: ApiError };

function useOrderList(path: string) {
  const [state, setState] = useState<ListState>({ path: "" });
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let active = true;
    api<Order[]>(path).then(
      (data) => active && setState({ path, data }),
      (error: unknown) =>
        active &&
        setState((current) => ({
          path,
          data: current.path === path ? current.data : undefined,
          error: toApiError(error),
        })),
    );
    return () => {
      active = false;
    };
  }, [path, version]);

  const reload = useCallback(() => setVersion((value) => value + 1), []);
  const replace = useCallback(
    (order: Order) =>
      setState((current) =>
        current.data
          ? { ...current, data: current.data.map((item) => (item.intent_id === order.intent_id ? order : item)) }
          : current,
      ),
    [],
  );
  const current = state.path === path;
  return {
    data: current ? state.data : undefined,
    error: current ? state.error : undefined,
    loading: !current,
    reload,
    replace,
  };
}

export function OrdersPage() {
  const accounts = useApi<Account[]>("/accounts");
  const [date, setDate] = useState(todayIst);
  const [accountId, setAccountId] = useState("");
  const [placing, setPlacing] = useState(false);
  const [placed, setPlaced] = useState<Order | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState<string | null>(null);
  const [modifying, setModifying] = useState<string | null>(null);
  const [detailVersion, setDetailVersion] = useState(0);
  const [failure, setFailure] = useState<string | null>(null);

  const query = new URLSearchParams({ limit: String(LIMIT) });
  if (date) query.set("date", date);
  if (accountId) query.set("account_id", accountId);
  const orders = useOrderList(`/orders?${query.toString()}`);

  const anyLive = orders.data?.some((order) => !order.final) ?? false;
  const interval = anyLive ? FAST_POLL_MS : SLOW_POLL_MS;
  usePolling(orders.reload, interval);

  const accountById = useMemo(() => new Map((accounts.data ?? []).map((account) => [account.id, account])), [accounts.data]);
  const columns = useMemo<SortColumns<Order, OrderColumn>>(
    () => ({
      instrument: (order) => order.instrument_name ?? order.instrument,
      time: (order) => Date.parse(order.created_at),
      account: (order) => order.account_label ?? accountById.get(order.account_id)?.label ?? `Account ${order.account_id}`,
      side: (order) => order.side,
      executed: (order) => order.filled_qty,
      avg: (order) => decimal(order.average_price),
      status: (order) => (statusOf(order.status) ?? UNKNOWN_STATUS).label,
      source: (order) => order.strategy_id ?? "Manual",
    }),
    [accountById],
  );
  const table = useSort("orders", columns);

  function onPlaced(order: Order) {
    setPlacing(false);
    setPlaced(order);
    setFailure(null);
    const today = todayIst();
    if (date !== today) setDate(today);
    if (accountId && Number(accountId) !== order.account_id) setAccountId("");
    orders.reload();
  }

  async function cancel(order: Order) {
    const name = order.instrument_name ?? order.instrument;
    const confirmed = window.confirm(
      `Cancel ${order.side === "BUY" ? "buy" : "sell"} ${name}? Every open part of this order is cancelled at the broker. Anything already filled stays filled.`,
    );
    if (!confirmed) return;
    setCancelling(order.intent_id);
    setFailure(null);
    try {
      const updated = await api<Order>(`/orders/${encodeURIComponent(order.intent_id)}/cancel`, { method: "POST" });
      orders.replace(updated);
      orders.reload();
    } catch (error) {
      setFailure(toApiError(error).message);
    } finally {
      setCancelling(null);
    }
  }

  async function notPlaced(order: Order) {
    const name = order.instrument_name ?? order.instrument;
    const book = order.account_label ? `${order.account_label}'s order book at the broker` : "the broker's order book";
    const confirmed = window.confirm(
      `Mark ${order.side === "BUY" ? "buy" : "sell"} ${name} as not at the broker? Do this only after checking ${book}: the order is marked rejected and Volrix stops looking for it, so a strategy that placed it may send a retry. If it is at the broker after all, Volrix won't track it.`,
    );
    if (!confirmed) return;
    setCancelling(order.intent_id);
    setFailure(null);
    try {
      const updated = await api<Order>(`/orders/${encodeURIComponent(order.intent_id)}/not-placed`, {
        method: "POST",
      });
      orders.replace(updated);
      orders.reload();
    } catch (error) {
      setFailure(toApiError(error).message);
    } finally {
      setCancelling(null);
    }
  }

  function onModified(order: Order) {
    setModifying(null);
    setFailure(null);
    orders.replace(order);
    orders.reload();
    setOpen(order.intent_id);
    setDetailVersion((value) => value + 1);
  }

  const isToday = date === todayIst();

  return (
    <>
      <PageHeader
        title="Orders"
        description="Every order Volrix sent to your brokers, manual or from a strategy, with live status."
        actions={
          !placing && (
            <Button
              variant="primary"
              onClick={() => {
                setPlacing(true);
                setPlaced(null);
              }}
            >
              Place order
            </Button>
          )
        }
      />

      {placing && (
        <PlaceOrderForm
          accounts={accounts.data}
          accountsError={accounts.error?.message}
          onPlaced={onPlaced}
          onClose={() => setPlacing(false)}
        />
      )}

      {placed && (
        <Notice tone="success" title="Order sent">
          {placed.side === "BUY" ? "Buy" : "Sell"} {quantityWithUnit(placed.quantity, placed.quantity_unit)} of{" "}
          {placed.instrument_name ?? placed.instrument}. Its status updates below.
        </Notice>
      )}

      <div className="search-bar strategy-filter" role="search" aria-label="Filter orders">
        <div className="field">
          <label htmlFor="orders-date">Day</label>
          <input
            id="orders-date"
            type="date"
            value={date}
            max={todayIst()}
            onChange={(event) => setDate(event.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="orders-account">Account</label>
          <select id="orders-account" value={accountId} onChange={(event) => setAccountId(event.target.value)}>
            <option value="">All accounts</option>
            {accounts.data?.map((account) => (
              <option key={account.id} value={account.id}>
                {account.label} ({account.broker_name})
              </option>
            ))}
          </select>
        </div>
        {orders.data && (
          <p className="field-hint order-refresh" aria-live="polite">
            {anyLive ? "Live: refreshing every 2 seconds" : "Refreshing every 15 seconds"}
          </p>
        )}
      </div>

      {failure && <Notice tone="danger">{failure}</Notice>}
      {orders.error && <Notice tone="danger">{orders.error.message}</Notice>}
      {orders.loading && !orders.error && <Skeleton lines={5} />}

      {orders.data && orders.data.length === 0 && (
        <EmptyState
          title={isToday ? "No orders today" : `No orders on ${formatDate(date)}`}
          action={
            !placing && !accounts.data?.length ? (
              <Link href="/connections/brokers">Add a broker account</Link>
            ) : undefined
          }
        >
          {accountId ? "Nothing for this account. " : ""}Orders you place here or that your strategies send show up in
          this list.
        </EmptyState>
      )}

      {orders.data && orders.data.length > 0 && (
        <div className="table-surface">
          <div className="table-scroll trade-table-scroll" tabIndex={0} role="region" aria-label="Order book">
            <table role="table" aria-label="Orders" className="data-table data-table-hover trade-table order-table">
              <thead role="rowgroup">
                <tr role="row">
                  <SortHeader table={table} column="instrument">Instrument</SortHeader>
                  <SortHeader table={table} column="time">Time</SortHeader>
                  <SortHeader table={table} column="account">Account</SortHeader>
                  <SortHeader table={table} column="side">Side</SortHeader>
                  <SortHeader table={table} column="executed" className="num" end>
                    Executed
                  </SortHeader>
                  <SortHeader table={table} column="avg" className="num" end>
                    Avg price
                  </SortHeader>
                  <SortHeader table={table} column="status">Status</SortHeader>
                  <SortHeader table={table} column="source">Source</SortHeader>
                  <th role="columnheader" scope="col">
                    <span className="visually-hidden">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody role="rowgroup">
                {table.apply(orders.data).map((order) => {
                  const expanded = open === order.intent_id;
                  const editing = modifying === order.intent_id && !order.final;
                  const account = accountById.get(order.account_id);
                  const status = statusOf(order.status) ?? UNKNOWN_STATUS;
                  return (
                    <Fragment key={order.intent_id}>
                      <tr role="row">
                        <td role="cell" data-column="Instrument" className="trade-row-primary">
                          <button
                            type="button"
                            className="row-toggle"
                            aria-expanded={expanded}
                            aria-controls={`order-${order.intent_id}`}
                            onClick={() => setOpen(expanded ? null : order.intent_id)}
                          >
                            <span className="cell-title">{order.instrument_name ?? order.instrument}</span>
                            <span className="cell-meta">{order.broker_symbol ?? order.instrument}</span>
                          </button>
                        </td>
                        <td role="cell" className="mono" data-column="Time" title={formatClockFull(order.created_at)}>
                          {formatClock(order.created_at)}
                        </td>
                        <td role="cell" data-column="Account">
                          <span className="account-cell">
                            <BrokerMark broker={order.broker} size="sm" />
                            <span>
                              {order.account_label ?? account?.label ?? `Account ${order.account_id}`}
                              {account && <span className="cell-meta">{account.broker_name}</span>}
                            </span>
                          </span>
                        </td>
                        <td role="cell" data-column="Side">
                          <span className={order.side === "BUY" ? "side side-buy" : "side side-sell"}>
                            {order.side === "BUY" ? "Buy" : "Sell"}
                          </span>
                          {order.after_market && <span className="chip">AMO</span>}
                          <span className="cell-meta">
                            {parentSentAs(order) ?? (
                              <>
                                {ORDER_TYPE[order.order_type]}
                                {order.price && <> {formatSegmentPrice(order.price, order.segment)}</>}
                              </>
                            )}
                            {order.trigger_price && (
                              <> · trigger {formatSegmentPrice(order.trigger_price, order.segment)}</>
                            )}
                            {" · "}
                            {PRODUCT[order.product]}
                            {order.validity === "IOC" && " · IOC"}
                            {order.leverage && <> · {order.leverage}x</>}
                          </span>
                        </td>
                        <td role="cell" className="num" data-column="Executed">
                          {executed(order.filled_qty, order.quantity, order.quantity_unit)}
                          {!order.final && order.pending_qty > 0 && (
                            <span className="cell-meta">{formatCount(order.pending_qty)} pending</span>
                          )}
                        </td>
                        <td role="cell" className="num" data-column="Avg price">
                          {formatSegmentPrice(order.average_price, order.segment)}
                        </td>
                        <td role="cell" className="order-status-cell" data-column="Status">
                          <StatusPill tone={status.tone}>{status.label}</StatusPill>
                          {order.unconfirmed && !order.final && (
                            <span className="cell-meta" title="The broker didn't answer the placement and the order isn't in its order book yet. Volrix keeps looking until the end of the day.">
                              <StatusPill tone="warning">Not confirmed by broker</StatusPill>
                            </span>
                          )}
                          {order.broker_status && (
                            <span className="cell-meta broker-status" title="Status as the broker reports it">
                              {order.broker_status}
                            </span>
                          )}
                          {order.reason && (
                            <span className="cell-meta order-reason">
                              <BrokerReason text={order.reason} />
                            </span>
                          )}
                          {order.said && <span className="cell-meta order-reason">{order.said}</span>}
                        </td>
                        <td role="cell" data-column="Source">
                          {order.strategy_id ? (
                            <span className="mono">{order.strategy_id}</span>
                          ) : (
                            <span className="muted">Manual</span>
                          )}
                        </td>
                        <td
                          role="cell"
                          className="num"
                          data-column="Actions"
                          data-actions={order.final ? "none" : undefined}
                        >
                          {!order.final && (
                            <span className="row-actions">
                              {order.unconfirmed ? (
                                <Button
                                  variant="secondary"
                                  size="sm"
                                  onClick={() => notPlaced(order)}
                                  busy={cancelling === order.intent_id}
                                  busyLabel="Marking…"
                                  disabled={cancelling !== null}
                                >
                                  Not at broker
                                </Button>
                              ) : (
                                <Button
                                  variant="secondary"
                                  size="sm"
                                  aria-expanded={editing}
                                  aria-controls={`order-${order.intent_id}`}
                                  onClick={() => setModifying(editing ? null : order.intent_id)}
                                >
                                  Modify
                                </Button>
                              )}
                              <Button
                                variant="danger"
                                size="sm"
                                onClick={() => cancel(order)}
                                busy={cancelling === order.intent_id}
                                busyLabel="Cancelling…"
                                disabled={cancelling !== null}
                              >
                                Cancel
                              </Button>
                            </span>
                          )}
                        </td>
                      </tr>
                      {(expanded || editing) && (
                        <tr role="row" className="detail-row" id={`order-${order.intent_id}`}>
                          <td role="cell" colSpan={COLUMNS}>
                            <div className="order-detail">
                              {editing && (
                                <ModifyOrderForm
                                  order={order}
                                  onModified={onModified}
                                  onClose={() => setModifying(null)}
                                />
                              )}
                              {expanded && <OrderDetailPanel key={detailVersion} order={order} interval={interval} />}
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
          {orders.data.length >= LIMIT && (
            <p className="table-footnote">Showing the latest {LIMIT}. Pick an account to narrow it down.</p>
          )}
        </div>
      )}
    </>
  );
}

function OrderDetailPanel({ order, interval }: { order: Order; interval: number }) {
  const detail = useApi<OrderDetail>(`/orders/${encodeURIComponent(order.intent_id)}`);
  usePolling(detail.reload, interval);
  const childTable = useSort("orders.children", CHILD_SORT);

  if (!detail.data) {
    return detail.error ? <Notice tone="danger">{detail.error.message}</Notice> : <Skeleton lines={3} />;
  }
  const data = detail.data;
  const seqByClient = new Map(data.children.map((child) => [child.client_id, child.seq]));
  const lastModify = latestModify(data.events);
  const overall =
    lastModify?.summary && lastModify.summary.status !== "REQUESTED" ? modifyOf(lastModify.summary.status) : null;
  const unit = data.quantity_unit;

  const facts = [
    {
      term: "Order",
      value: `${parentSentAs(data) ?? ORDER_TYPE[data.order_type]} · ${PRODUCT[data.product]} · ${data.validity}`,
    },
    { term: "Limit price", value: formatSegmentPrice(data.price, data.segment) },
    { term: "Trigger price", value: formatSegmentPrice(data.trigger_price, data.segment) },
    {
      term: "Lot size",
      value: unit === "lots" && data.lot_size ? `${formatCount(data.lot_size)} units` : "—",
    },
    { term: "Max per child", value: data.max_child_qty ? quantityWithUnit(data.max_child_qty, unit) : "No limit" },
    ...(data.broker === "delta"
      ? [{ term: "Leverage", value: data.leverage ? `${data.leverage}x` : "Not known" }]
      : []),
    { term: "Last update", value: formatClockFull(data.updated_at) },
  ];

  return (
    <div className="order-detail">
      {detail.error && <Notice tone="warning">Couldn&apos;t refresh: {detail.error.message}</Notice>}
      <dl className="fact-grid">
        {facts.map((fact) => (
          <div key={fact.term}>
            <dt>{fact.term}</dt>
            <dd>{fact.value}</dd>
          </div>
        ))}
        <div>
          <dt>Order id</dt>
          <dd className="mono">{data.intent_id}</dd>
        </div>
      </dl>

      {lastModify && (
        <section aria-label="Last modify">
          <h3 className="detail-heading">
            Last modify <span className="muted" title={formatClockFull(lastModify.at)}>({formatClock(lastModify.at)})</span>
          </h3>
          {lastModify.summary?.message && <p className="field-hint">{lastModify.summary.message}</p>}
          {lastModify.children.length === 0 ? (
            <p className="muted">Waiting for the broker&apos;s answer…</p>
          ) : (
            <ul className="modify-results">
              {lastModify.children.map((event) => {
                const outcome = modifyOf(event.status);
                return (
                  <li key={event.client_id}>
                    <span className="modify-child">
                      <span className="chip event-chip">#{seqByClient.get(event.client_id ?? "") ?? "?"}</span>
                      <span className="mono">{event.client_id}</span>
                    </span>
                    <StatusPill tone={outcome.tone}>{outcome.label}</StatusPill>
                    {event.message && <span className="muted">{event.message}</span>}
                  </li>
                );
              })}
            </ul>
          )}
          {overall && (
            <p className="field-hint">
              Overall: <StatusPill tone={overall.tone}>{overall.label}</StatusPill>
            </p>
          )}
        </section>
      )}

      <section aria-label="Child orders">
        <h3 className="detail-heading">
          Child orders <span className="muted">({data.children.length})</span>
        </h3>
        {data.children.length === 0 ? (
          <p className="muted">Nothing sent to the broker yet.</p>
        ) : (
          <div className="table-scroll nested-table" tabIndex={0} role="region" aria-label="Child orders table">
            <table className="data-table">
              <thead>
                <tr>
                  <SortHeader table={childTable} column="seq">#</SortHeader>
                  <SortHeader table={childTable} column="client">Our id</SortHeader>
                  <SortHeader table={childTable} column="broker">Broker id</SortHeader>
                  <SortHeader table={childTable} column="exchange">Exchange id</SortHeader>
                  <SortHeader table={childTable} column="status">Status</SortHeader>
                  <SortHeader table={childTable} column="executed" className="num" end>
                    Executed
                  </SortHeader>
                  <SortHeader table={childTable} column="avg" className="num" end>
                    Avg price
                  </SortHeader>
                  <SortHeader table={childTable} column="reason">Broker&apos;s reason</SortHeader>
                </tr>
              </thead>
              <tbody>
                {childTable.apply(data.children).map((child) => (
                  <ChildRow
                    key={child.client_id}
                    child={child}
                    unit={unit}
                    lotSize={data.lot_size}
                    segment={data.segment}
                  />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {data.events.length > 0 && (
        <section aria-label="History">
          <h3 className="detail-heading">History</h3>
          <ol className="event-list">
            {data.events.map((event, index) => (
              <EventItem
                key={`${event.at}-${index}`}
                event={event}
                seq={event.client_id ? seqByClient.get(event.client_id) : undefined}
                unit={unit}
                segment={data.segment}
              />
            ))}
          </ol>
        </section>
      )}
    </div>
  );
}

const CHILD_COLUMNS = 8;

function ChildRow({
  child,
  unit,
  lotSize,
  segment,
}: {
  child: ChildOrder;
  unit: Order["quantity_unit"];
  lotSize: number | null;
  segment: string;
}) {
  const status = statusOf(child.status) ?? UNKNOWN_STATUS;
  return (
    <>
      <tr className={child.trades.length > 0 ? "child-with-trades" : undefined}>
        <td>{child.seq}</td>
        <td className="mono">{child.client_id}</td>
        <td className="mono">{child.broker_order_id ?? <span className="muted">—</span>}</td>
        <td className="mono">{child.exchange_order_id ?? <span className="muted">—</span>}</td>
        <td>
          <StatusPill tone={status.tone}>{status.label}</StatusPill>
          {child.broker_status && (
            <span className="cell-meta broker-status" title="Status as the broker reports it">
              {child.broker_status}
            </span>
          )}
          {child.modifications > 0 && <span className="cell-meta">Modified {child.modifications}×</span>}
          {child.protection && <span className="cell-meta">Sent as {sentAs(child, segment)}</span>}
        </td>
        <td className="num">
          {executed(child.filled_qty, child.quantity, unit)}
          {child.broker_quantity !== child.quantity && (
            <span className="cell-meta">{formatCount(child.broker_quantity)} at the broker</span>
          )}
          {!["EXECUTED", "CANCELLED", "REJECTED"].includes(child.status) && child.pending_qty > 0 && (
            <span className="cell-meta">{formatCount(child.pending_qty)} pending</span>
          )}
          {child.cancelled_qty > 0 && <span className="cell-meta">{formatCount(child.cancelled_qty)} cancelled</span>}
        </td>
        <td className="num">{formatSegmentPrice(child.average_price, segment)}</td>
        <td className="order-reason">
          {child.reason ? <BrokerReason text={child.reason} /> : <span className="muted">—</span>}
          {child.said && <span className="cell-meta">{child.said}</span>}
          {child.placed_at && <span className="cell-meta" title={formatClockFull(child.placed_at)}>Placed {formatClock(child.placed_at)}</span>}
        </td>
      </tr>
      {child.trades.length > 0 && (
        <tr className="trade-row">
          <td />
          <td colSpan={CHILD_COLUMNS - 1}>
            <TradeList trades={child.trades} unit={unit} lotSize={lotSize} segment={segment} />
          </td>
        </tr>
      )}
    </>
  );
}

function TradeList({
  trades,
  unit,
  lotSize,
  segment,
}: {
  trades: Trade[];
  unit: Order["quantity_unit"];
  lotSize: number | null;
  segment: string;
}) {
  return (
    <ul className="trade-list" aria-label="Trades">
      {trades.map((trade) => (
        <li key={trade.trade_id}>
          <span className="mono event-time" title={formatClockFull(trade.at)}>{formatClock(trade.at)}</span>
          <span>
            Trade <span className="mono">{trade.trade_id}</span>: {quantityWithUnit(trade.quantity, unit)} @{" "}
            {formatSegmentPrice(trade.price, segment)}
            {unit === "lots" && lotSize && lotSize > 1 && trade.broker_quantity !== trade.quantity && (
              <span className="muted"> ({formatCount(trade.broker_quantity)} units)</span>
            )}
          </span>
        </li>
      ))}
    </ul>
  );
}

function EventItem({
  event,
  seq,
  unit,
  segment,
}: {
  event: OrderEvent;
  seq: number | undefined;
  unit: Order["quantity_unit"];
  segment: string;
}) {
  if (event.kind === "rate_limit") {
    return (
      <li className="muted">
        <span className="mono event-time" title={formatClockFull(event.at)}>{formatClock(event.at)}</span>
        <span className="event-body">
          {seq !== undefined && <span className="chip event-chip">#{seq}</span>}
          Waiting for rate limit{event.message && <> · {event.message}</>}
        </span>
      </li>
    );
  }
  const what =
    event.kind === "status"
      ? (statusOf(event.status)?.label ?? event.status ?? "Status")
      : event.kind === "modify"
        ? `Modify: ${modifyOf(event.status).label.toLowerCase()}`
        : event.kind === "leverage"
          ? "Leverage"
          : "Note";
  return (
    <li>
      <span className="mono event-time" title={formatClockFull(event.at)}>{formatClock(event.at)}</span>
      <span className="event-body">
        {seq !== undefined && <span className="chip event-chip">#{seq}</span>}
        <span className="cell-title">{what}</span>
        {event.broker_status && <span className="mono muted"> ({event.broker_status})</span>}
        {event.filled_qty !== null && event.filled_qty > 0 && (
          <>
            {" "}
            · {quantityWithUnit(event.filled_qty, unit)} executed
            {event.average_price && <> @ {formatSegmentPrice(event.average_price, segment)}</>}
          </>
        )}
        {event.message && <span className="muted"> · {event.message}</span>}
      </span>
    </li>
  );
}

type ModifyRound = { at: string; summary: OrderEvent | null; children: OrderEvent[] };

function latestModify(events: OrderEvent[]): ModifyRound | null {
  let start = -1;
  events.forEach((event, index) => {
    if (event.kind === "modify" && event.client_id === null && event.status === "REQUESTED") start = index;
  });
  if (start === -1) start = events.findIndex((event) => event.kind === "modify");
  if (start === -1) return null;

  const round = events.slice(start).filter((event) => event.kind === "modify");
  const byChild = new Map<string, OrderEvent>();
  let summary: OrderEvent | null = null;
  for (const event of round) {
    if (event.client_id) byChild.set(event.client_id, event);
    else summary = event;
  }
  return { at: round[0].at, summary, children: [...byChild.values()] };
}
