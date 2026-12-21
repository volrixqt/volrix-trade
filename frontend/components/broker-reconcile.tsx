"use client";

import { Fragment, useCallback, useEffect, useState, type ReactNode } from "react";

import {
  api,
  toApiError,
  type AccountReconcile,
  type ReconcileLine,
  type ReconcilePair,
  type ReconcileStatus,
} from "@/lib/api";
import { formatClock, formatClockFull, formatClockSeconds, formatCount, formatPrice } from "@/lib/format";

import { BrokerMark } from "./broker-mark";
import { ChevronIcon, RetryIcon } from "./icons";
import { Pnl } from "./strategy-badges";
import { Notice, Skeleton } from "./ui";

const POLL_MS = 30_000;

type Tone = "ok" | "warn" | "danger" | "muted";

const STATUS: Record<ReconcileStatus, { tone: Tone; text: string }> = {
  match: { tone: "ok", text: "Matches our orders" },
  carried: { tone: "muted", text: "Carried" },
  history: { tone: "muted", text: "Partly checked" },
  legs: { tone: "danger", text: "Legs differ" },
  qty: { tone: "danger", text: "Qty differs" },
  avg: { tone: "warn", text: "Avg differs" },
  not_ours: { tone: "danger", text: "Not placed here" },
  missing: { tone: "danger", text: "Missing at broker" },
  order: { tone: "warn", text: "Order differs" },
  pnl: { tone: "warn", text: "P&L differs" },
  unit: { tone: "warn", text: "Check by hand" },
};

const PAIR: Record<ReconcilePair["kind"], { tone: Tone; text: string }> = {
  match: { tone: "ok", text: "Same" },
  differs: { tone: "warn", text: "Differs" },
  missing: { tone: "danger", text: "Missing at broker" },
  beyond_book: { tone: "muted", text: "Older than the broker's book" },
  not_sent: { tone: "muted", text: "Never sent" },
  not_ours: { tone: "danger", text: "Not placed here" },
  tagged: { tone: "warn", text: "Volrix tag, not in our orders" },
};

const STATE_TEXT: Record<string, string> = {
  logged_out: "Not logged in, so the broker can't be asked.",
  expired: "The broker ended the session. Log in again.",
  unsupported: "This broker doesn't report its book.",
};

function num(value: string | null | undefined): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function signed(value: number): string {
  return `${value > 0 ? "+" : value < 0 ? "−" : ""}${formatCount(Math.abs(value))}`;
}

function money(currency: string): "INR" | "USD" {
  return currency === "USD" ? "USD" : "INR";
}

function fill(qty: number | null | undefined, avg: string | null | undefined): string {
  if (!qty) return "—";
  const price = num(avg);
  return price === null ? formatCount(qty) : `${formatCount(qty)} @ ${formatPrice(price)}`;
}

function Chip({ tone, children }: { tone: Tone; children: string }) {
  return (
    <span className="bp-verdict" data-tone={tone}>
      <span className="bp-dot" />
      {children}
    </span>
  );
}

function Clock({ value }: { value: string | null | undefined }) {
  if (!value) return <span className="bp-muted">—</span>;
  return (
    <time dateTime={value} title={formatClockFull(value)}>
      {formatClockSeconds(value)}
    </time>
  );
}

type Summary = {
  open: number;
  brokerFills: number;
  ourFills: number;
  realised: number | null;
  ourRealised: number | null;
  currency: "INR" | "USD";
};

function summarise(account: AccountReconcile): Summary {
  let open = 0;
  let brokerFills = 0;
  let ourFills = 0;
  let realised: number | null = null;
  let ourRealised: number | null = null;
  for (const line of account.lines) {
    if ((line.broker?.net_qty ?? 0) !== 0) open += 1;
    for (const pair of line.orders) {
      if (pair.broker && pair.broker.filled_qty > 0) brokerFills += 1;
      if (pair.ours && pair.ours.filled_qty > 0) ourFills += 1;
    }
    const theirs = num(line.broker?.realised_pnl);
    if (theirs !== null) realised = (realised ?? 0) + theirs;
    const mine = num(line.ours.realised_pnl);
    if (mine !== null && (line.ours.buy_qty || line.ours.sell_qty)) ourRealised = (ourRealised ?? 0) + mine;
  }
  return { open, brokerFills, ourFills, realised, ourRealised, currency: money(account.lines[0]?.currency ?? "INR") };
}

const FOLDED_KEY = "volrix.reconcile.folded";

function readFolded(): number[] {
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(FOLDED_KEY) ?? "[]");
    return Array.isArray(value) ? value.filter((item): item is number => typeof item === "number") : [];
  } catch {
    return [];
  }
}

function saveFolded(ids: number[]) {
  try {
    window.localStorage.setItem(FOLDED_KEY, JSON.stringify(ids));
  } catch {}
}

function AccountRow({
  account,
  onRetry,
  busy,
  folded,
  onFold,
}: {
  account: AccountReconcile;
  onRetry: () => void;
  busy: boolean;
  folded: boolean;
  onFold: () => void;
}) {
  const ok = account.state === "ok";
  const summary = summarise(account);
  const traded = summary.brokerFills > 0 || summary.ourFills > 0;
  const lines = account.lines.length;
  return (
    <tr
      className="rc-account"
      data-problems={account.problems > 0 || !ok || undefined}
      data-folded={folded || undefined}
      onClick={(event) => {
        if (lines === 0 || (event.target as HTMLElement).closest("a, button:not(.rc-fold)")) return;
        onFold();
      }}
    >
      <td colSpan={7}>
        <div className="rc-account-cell">
          <span className="rc-account-name">
            {lines > 0 ? (
              <button
                type="button"
                className="rc-toggle rc-fold"
                aria-expanded={!folded}
                aria-label={`${folded ? "Show" : "Hide"} ${account.label}'s instruments`}
                title={folded ? `Show ${lines} ${lines === 1 ? "instrument" : "instruments"}` : "Hide the instruments"}
                onClick={(event) => {
                  event.stopPropagation();
                  onFold();
                }}
              >
                <ChevronIcon size={13} className="rc-chevron" />
              </button>
            ) : (
              <span className="rc-fold-space" aria-hidden="true" />
            )}
            <BrokerMark broker={account.broker} size="sm" />
            <strong>{account.label}</strong>
            {folded && lines > 0 && (
              <span className="bp-muted">
                {lines} {lines === 1 ? "instrument" : "instruments"} hidden
              </span>
            )}
          </span>
          {ok ? (
            <span className="rc-facts">
              <span>{summary.open ? `${summary.open} open` : "Flat"}</span>
              <span>
                {traded ? (
                  <>
                    {formatCount(summary.brokerFills)} {summary.brokerFills === 1 ? "fill" : "fills"} at the broker ·{" "}
                    {formatCount(summary.ourFills)} ours
                  </>
                ) : (
                  "No trades today"
                )}
              </span>
              {(summary.realised !== null || (traded && summary.ourRealised !== null)) && (
                <span>
                  Realised{" "}
                  <Pnl value={summary.realised ?? summary.ourRealised} currency={summary.currency} />
                  {summary.realised === null && <span className="bp-muted"> (ours)</span>}
                </span>
              )}
              {account.fetched_at && (
                <span className="bp-muted" title={formatClockFull(account.fetched_at)}>
                  read {formatClock(account.fetched_at)}
                </span>
              )}
            </span>
          ) : (
            <span className="rc-facts rc-error">{account.error || STATE_TEXT[account.state] || "The broker didn't answer."}</span>
          )}
          <span className="rc-account-status">
            {ok ? (
              account.problems ? (
                <Chip tone="danger">{`${account.problems} to check`}</Chip>
              ) : account.lines.length ? (
                <Chip tone="ok">Matches our orders</Chip>
              ) : (
                <Chip tone="muted">Nothing today</Chip>
              )
            ) : (
              <>
                <Chip tone={account.state === "logged_out" ? "muted" : "warn"}>
                  {account.state === "logged_out" ? "Not logged in" : "Couldn't read"}
                </Chip>
                {account.state !== "logged_out" && (
                  <button type="button" className="button button-secondary button-sm rc-retry" disabled={busy} onClick={onRetry}>
                    <RetryIcon size={12} /> {busy ? "Asking…" : "Retry"}
                  </button>
                )}
              </>
            )}
          </span>
        </div>
      </td>
    </tr>
  );
}

function Compare({
  broker,
  ours,
  same,
}: {
  broker: ReactNode;
  ours: ReactNode;
  same: boolean;
}) {
  return (
    <>
      <span className="rc-broker">{broker}</span>
      <span className="rc-ours" data-differs={!same || undefined}>
        ours {ours}
      </span>
    </>
  );
}

function LineRow({ line, open, onToggle }: { line: ReconcileLine; open: boolean; onToggle: () => void }) {
  const status = STATUS[line.status];
  const position = line.broker;
  const brokerNet = position ? position.net_qty : line.broker_today.net_qty;
  const todayNet = line.carried_qty === null ? null : brokerNet - line.carried_qty;
  const buy: [number | null | undefined, string | null | undefined] = position
    ? [position.buy_qty ?? line.broker_today.buy_qty, position.buy_avg ?? line.broker_today.buy_avg]
    : [line.broker_today.buy_qty, line.broker_today.buy_avg];
  const sell: [number | null | undefined, string | null | undefined] = position
    ? [position.sell_qty ?? line.broker_today.sell_qty, position.sell_avg ?? line.broker_today.sell_avg]
    : [line.broker_today.sell_qty, line.broker_today.sell_avg];
  const currency = money(line.currency);
  const brokerRealised = num(position?.realised_pnl);
  const ourRealised = line.ours.buy_qty || line.ours.sell_qty ? num(line.ours.realised_pnl) : null;
  const realisedSame =
    line.realised_note !== null || brokerRealised === null || ourRealised === null || !line.checks.some((check) => check.kind === "pnl");
  const closed = brokerNet === 0 && line.ours.net_qty === 0;
  return (
    <tr className="rc-line" data-status={line.status} data-closed={(closed && line.status === "match") || undefined}>
      <td>
        <button type="button" className="rc-toggle" aria-expanded={open} onClick={onToggle}>
          <ChevronIcon size={13} className="rc-chevron" />
          <span className="bp-inst">
            {line.name}
            <span className="bp-muted">
              {[line.product?.toLowerCase(), `${line.orders.length} ${line.orders.length === 1 ? "order" : "orders"}`]
                .filter(Boolean)
                .join(" · ")}
            </span>
          </span>
        </button>
      </td>
      <td className="bp-num">
        <Compare
          broker={
            <>
              <strong>{signed(brokerNet)}</strong>
              {todayNet !== null && line.carried_qty !== 0 && <span className="bp-muted"> ({signed(todayNet)} today)</span>}
            </>
          }
          ours={signed(line.ours.net_qty)}
          same={todayNet === null || todayNet === line.ours.net_qty}
        />
      </td>
      <td className="bp-num">
        <Compare
          broker={fill(buy[0], buy[1])}
          ours={fill(line.ours.buy_qty, line.ours.buy_avg)}
          same={!line.checks.some((check) => check.text.startsWith("Buy"))}
        />
      </td>
      <td className="bp-num">
        <Compare
          broker={fill(sell[0], sell[1])}
          ours={fill(line.ours.sell_qty, line.ours.sell_avg)}
          same={!line.checks.some((check) => check.text.startsWith("Sell"))}
        />
      </td>
      <td className="bp-num">
        <Compare
          broker={brokerRealised === null ? <span className="bp-muted">—</span> : <Pnl value={brokerRealised} currency={currency} />}
          ours={ourRealised === null ? "—" : <Pnl value={ourRealised} currency={currency} />}
          same={realisedSame}
        />
      </td>
      <td className="bp-num">
        {line.legs_qty === null ? (
          <span className="bp-muted">—</span>
        ) : (
          <span className="rc-ours" data-differs={line.checks.some((check) => check.kind === "legs") || undefined}>
            {signed(line.legs_qty)}
          </span>
        )}
      </td>
      <td>
        <span title={line.checks.map((check) => check.text).join("\n") || undefined}>
          <Chip tone={status.tone}>{status.text}</Chip>
        </span>
      </td>
    </tr>
  );
}

function OrderSide({ pair, side }: { pair: ReconcilePair; side: "broker" | "ours" }) {
  if (side === "broker") {
    const row = pair.broker;
    if (!row) return <span className="bp-muted">Not in the broker&apos;s book</span>;
    return (
      <span className="rc-order">
        <span>
          <b data-side={row.side}>{row.side ?? "?"}</b> {formatCount(row.filled_qty)}/{formatCount(row.quantity)}
          {num(row.average_price) !== null && ` @ ${formatPrice(num(row.average_price))}`}
          <span className="bp-muted"> · {row.status.toLowerCase()}</span>
        </span>
        <span className="rc-ids">
          {row.order_id}
          {row.client_id && <> · {row.client_id}</>} · <Clock value={row.exchange_at ?? row.placed_at} />
        </span>
      </span>
    );
  }
  const row = pair.ours;
  if (!row) return <span className="bp-muted">{pair.kind === "tagged" ? "Not in this app's orders" : "Not placed by this app"}</span>;
  return (
    <span className="rc-order">
      <span>
        <b data-side={row.side}>{row.side}</b> {formatCount(row.filled_qty)}/{formatCount(row.quantity)}
        {num(row.average_price) !== null && ` @ ${formatPrice(num(row.average_price))}`}
        <span className="bp-muted"> · {row.status.toLowerCase()}</span>
      </span>
      <span className="rc-ids">
        {row.intent_id} · {row.client_id} · <Clock value={row.placed_at} />
      </span>
    </span>
  );
}

function Orders({ line }: { line: ReconcileLine }) {
  const notes = [
    ...line.checks.filter((check) => check.kind !== "order" && check.kind !== "missing" && check.kind !== "not_ours").map((check) => check.text),
    ...(line.realised_note ? [line.realised_note] : []),
  ];
  return (
    <tr className="rc-detail">
      <td colSpan={7}>
        {notes.length > 0 && (
          <ul className="rc-notes">
            {notes.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
        )}
        {line.orders.length === 0 ? (
          <p className="bp-muted rc-empty">No orders today on either side; the position is from before today.</p>
        ) : (
          <table className="rc-orders">
            <thead>
              <tr>
                <th>Broker order</th>
                <th>Our order</th>
                <th>Compared</th>
              </tr>
            </thead>
            <tbody>
              {line.orders.map((pair, index) => {
                const verdict = PAIR[pair.kind];
                return (
                  <tr key={pair.broker?.order_id ?? pair.ours?.client_id ?? index} data-kind={pair.kind}>
                    <td>
                      <OrderSide pair={pair} side="broker" />
                    </td>
                    <td>
                      <OrderSide pair={pair} side="ours" />
                    </td>
                    <td>
                      <Chip tone={verdict.tone}>{verdict.text}</Chip>
                      {pair.problems.length > 0 && pair.kind === "differs" && (
                        <span className="rc-problems">{pair.problems.join("; ")}</span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </td>
    </tr>
  );
}

export function BrokerReconcile() {
  const [accounts, setAccounts] = useState<AccountReconcile[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  const [retrying, setRetrying] = useState<Set<number>>(() => new Set());
  const [folded, setFolded] = useState<Set<number>>(() => new Set());
  useEffect(() => {
    const stored = readFolded();
    if (stored.length === 0) return;
    const timer = window.setTimeout(() => setFolded(new Set(stored)), 0);
    return () => window.clearTimeout(timer);
  }, []);
  const fold = (accountId: number) =>
    setFolded((current) => {
      const next = new Set(current);
      if (next.has(accountId)) next.delete(accountId);
      else next.add(accountId);
      saveFolded([...next]);
      return next;
    });

  const load = useCallback(() => {
    api<AccountReconcile[]>("/reconcile").then(
      (data) => {
        setAccounts(data);
        setError(null);
      },
      (reason: unknown) => setError(toApiError(reason).message),
    );
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(load, 0);
    return () => window.clearTimeout(timer);
  }, [load]);
  useEffect(() => {
    const timer = window.setInterval(() => document.visibilityState === "visible" && load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  const retry = (id: number) => {
    setRetrying((current) => new Set(current).add(id));
    api<AccountReconcile>(`/accounts/${id}/reconcile?max_age_ms=0`)
      .then(
        (fresh) => setAccounts((current) => current?.map((account) => (account.account_id === id ? fresh : account)) ?? current),
        (reason: unknown) =>
          setAccounts(
            (current) =>
              current?.map((account) =>
                account.account_id === id ? { ...account, error: toApiError(reason).message } : account,
              ) ?? current,
          ),
      )
      .finally(() =>
        setRetrying((current) => {
          const next = new Set(current);
          next.delete(id);
          return next;
        }),
      );
  };

  const toggle = (key: string) =>
    setOpen((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  const ordered = accounts
    ? [...accounts].sort(
        (a, b) =>
          Number(b.problems > 0) - Number(a.problems > 0) ||
          Number(b.lines.length > 0) - Number(a.lines.length > 0) ||
          Number(a.state !== "ok") - Number(b.state !== "ok"),
      )
    : null;
  const problems = accounts?.reduce((sum, account) => sum + account.problems, 0) ?? 0;

  return (
    <section className="rc" aria-labelledby="rc-title">
      <header className="rc-head">
        <h2 id="rc-title">Today at each broker, against our orders</h2>
        {accounts && (
          <span className="bp-muted">
            {problems ? `${problems} to check` : "every fill accounted for"}
          </span>
        )}
      </header>
      <p className="bp-intro">
        The broker&apos;s net, buys, sells and realised P&amp;L for today next to the same figures summed from the orders
        Volrix placed through that account. Click a row for its orders side by side. A position from before today is
        compared on today&apos;s trades only.
      </p>
      {error && <Notice tone="danger">{error}</Notice>}
      {!ordered ? (
        error ? null : <Skeleton lines={3} />
      ) : (
        <div className="rc-card">
          <div className="bp-scroll rc-scroll">
            <table className="bp-table rc-table">
              <thead>
                <tr>
                  <th>Instrument</th>
                  <th className="bp-num" title="Net quantity: broker, then ours (today's orders)">
                    Net
                  </th>
                  <th className="bp-num">Bought</th>
                  <th className="bp-num">Sold</th>
                  <th className="bp-num">Realised</th>
                  <th className="bp-num" title="Net open quantity of the strategies' legs">
                    Legs
                  </th>
                  <th>Our orders</th>
                </tr>
              </thead>
              <tbody>
                {ordered.map((account) => (
                  <Fragment key={account.account_id}>
                    <AccountRow
                      account={account}
                      busy={retrying.has(account.account_id)}
                      onRetry={() => retry(account.account_id)}
                      folded={folded.has(account.account_id)}
                      onFold={() => fold(account.account_id)}
                    />
                    {!folded.has(account.account_id) && account.lines.map((line) => {
                      const key = `${account.account_id}:${line.key}`;
                      return (
                        <Fragment key={key}>
                          <LineRow line={line} open={open.has(key)} onToggle={() => toggle(key)} />
                          {open.has(key) && <Orders line={line} />}
                        </Fragment>
                      );
                    })}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}
