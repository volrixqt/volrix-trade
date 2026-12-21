"use client";

import Link from "next/link";
import { Fragment, useCallback, useEffect, useMemo, useState } from "react";

import { api, toApiError, type ApiError, type LegList, type LegOut, type LegRow, type LegRowAccount } from "@/lib/api";
import {
  accountEntryAt,
  accountExitAt,
  accountPnl,
  heldLots,
  legMoney,
  legPnl,
  nothingFilled,
} from "@/lib/fills";
import { shownCurrency, shownPnl } from "@/lib/display-currency";
import { formatAmountIn, formatClockFull, formatCount, formatPrice, type Currency } from "@/lib/format";
import { useMonitor } from "@/lib/monitor";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { BrokerMark } from "./broker-mark";
import { BrokerReason } from "./broker-reason";
import { useDeltaView } from "./funds";
import { ChevronIcon } from "./icons";
import { AccountActions, LegRowActions } from "./leg-actions";
import { Clock, LegDetailPanel } from "./leg-detail";
import { PHASE, accountStatus, coinsText, exitReasonLabel, legCurrency, legUnit } from "./leg-format";
import { SortHeader } from "./sortable";
import { ModeBadge, Pnl } from "./strategy-badges";
import { StatusPill, type Tone } from "./ui";

const STALE_MS = 90_000;

type LegSortKey = "name" | "qty" | "entry" | "price" | "pnl" | "state";

const LEG_COLUMNS: SortColumns<LegRow, LegSortKey> = {
  name: (leg) => leg.display,
  qty: (leg) => leg.lots,
  entry: (leg) => leg.entry_price,
  price: (leg) => (leg.final ? leg.exit_price : leg.mark),
  pnl: (leg) => legPnl(leg),
  state: (leg) => leg.phase,
};

type ListState = { path: string; data?: LegList; error?: ApiError; at?: number };

export function useLegList(path: string | null) {
  const [state, setState] = useState<ListState>({ path: "" });
  const [version, setVersion] = useState(0);

  useEffect(() => {
    if (path === null) return;
    let active = true;
    api<LegList>(path).then(
      (data) => active && setState({ path, data, at: Date.now() }),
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
  const current = state.path === path;
  return {
    data: current ? state.data : undefined,
    error: current ? state.error : undefined,
    at: current ? state.at : undefined,
    loading: path !== null && !current,
    reload,
  };
}

export function useLiveLegs(strategyId?: string | number): LegRow[] | null {
  const { data } = useMonitor();
  const all = data?.legs;
  return useMemo(() => {
    if (!all) return null;
    if (strategyId === undefined) return all;
    return all.filter((leg) => leg.strategy_id === String(strategyId));
  }, [all, strategyId]);
}

function needsAttention(leg: Pick<LegRow, "phase" | "attention">): boolean {
  return leg.attention || leg.phase === "attention";
}

export function sortLegs<T extends LegRow>(legs: T[]): T[] {
  const rank = (leg: LegRow) => (needsAttention(leg) && !leg.final ? 0 : leg.final ? 2 : 1);
  const time = (leg: LegRow) => Date.parse(leg.exit_at ?? leg.entry_at ?? leg.updated_at ?? "") || 0;
  return [...legs].sort((a, b) => rank(a) - rank(b) || time(b) - time(a));
}

export function PhaseBadge({ leg }: { leg: Pick<LegRow, "phase"> }) {
  if (leg.phase === "attention") return <span className="attention-badge">Attention</span>;
  const phase = PHASE[leg.phase] ?? { tone: "neutral" as Tone, label: leg.phase };
  return <StatusPill tone={phase.tone}>{phase.label}</StatusPill>;
}

type Totals = {
  open: number;
  waiting: number;
  closed: number;
  unfilled: number;
  attention: number;
  money: Map<Currency, { open: number | null; booked: number }>;
};

export function legTotals(legs: LegRow[]): Totals {
  const money = new Map<Currency, { open: number | null; booked: number }>();
  let open = 0;
  let waiting = 0;
  let closed = 0;
  let unfilled = 0;
  let attention = 0;
  for (const leg of legs) {
    const currency = legCurrency(leg);
    const slot = money.get(currency) ?? { open: 0, booked: 0 };
    const own = legMoney(leg);
    slot.booked += own.booked;
    if (!leg.final) slot.open = slot.open === null || own.open === null ? null : slot.open + own.open;
    money.set(currency, slot);
    if (leg.final && nothingFilled(leg)) unfilled += 1;
    else if (leg.final) closed += 1;
    else if (leg.state === "WT") waiting += 1;
    else open += 1;
    if (!leg.final && needsAttention(leg)) attention += 1;
  }
  return { open, waiting, closed, unfilled, attention, money };
}

export function LegStats({ legs, closedOnly }: { legs: LegRow[]; closedOnly?: boolean }) {
  const totals = legTotals(legs);
  return (
    <div className="leg-stats">
      {!closedOnly && (
        <span>
          <strong>{totals.open}</strong> open
        </span>
      )}
      {totals.waiting > 0 && (
        <span>
          <strong>{totals.waiting}</strong> waiting
        </span>
      )}
      <span>
        <strong>{totals.closed}</strong> closed
      </span>
      {totals.unfilled > 0 && (
        <span title="Legs whose entry never filled in any account">
          <strong>{totals.unfilled}</strong> not filled
        </span>
      )}
      {totals.attention > 0 && (
        <span className="text-danger">
          <strong>{totals.attention}</strong> need attention
        </span>
      )}
      {[...totals.money].map(([currency, item]) => (
        <Fragment key={currency}>
          {!closedOnly && (
            <span>
              Open <Pnl value={item.open} currency={currency} />
            </span>
          )}
          <span>
            Booked <Pnl value={Math.round(item.booked * 10_000) / 10_000} currency={currency} />
          </span>
        </Fragment>
      ))}
    </div>
  );
}

function LevelsCell({ leg }: { leg: LegRow }) {
  if (leg.state === "WT" && leg.wait_trigger) {
    return (
      <span className="lt-levels">
        <span>
          <span className="lt-kind">IN</span>
          {leg.wait_trigger.direction === "up" ? "≥" : "≤"} {formatPrice(leg.wait_trigger.value)}
        </span>
      </span>
    );
  }
  const stop = leg.sl_levels[leg.primary_sl ?? 0] ?? leg.sl_levels[0];
  const target = leg.target_levels[0];
  const more = Math.max(0, leg.sl_levels.length - 1) + Math.max(0, leg.target_levels.length - 1);
  const title = [
    ...leg.sl_levels.map((level, index) => `SL ${index + 1}: ${formatPrice(level.value)}${level.isSpot ? " underlying" : ""}${index === leg.primary_sl && leg.trail_on ? " (trailing)" : ""}`),
    ...leg.target_levels.map((level, index) => `Target ${index + 1}: ${formatPrice(level.value)}${level.isSpot ? " underlying" : ""}`),
  ].join("\n");
  return (
    <span className="lt-levels" title={title || undefined}>
      <span data-hit={leg.hit_sl !== null || undefined}>
        <span className="lt-kind">SL</span>
        {stop ? (
          <>
            {formatPrice(stop.value)}
            {stop.isSpot && <span className="lt-spot">U</span>}
            {leg.trail_on && <span className="lt-trail" aria-label="trailing">↗</span>}
          </>
        ) : (
          <span className="muted">—</span>
        )}
      </span>
      <span data-hit={leg.hit_target !== null || undefined}>
        <span className="lt-kind">TG</span>
        {target ? (
          <>
            {formatPrice(target.value)}
            {target.isSpot && <span className="lt-spot">U</span>}
          </>
        ) : (
          <span className="muted">—</span>
        )}
        {more > 0 && <span className="lt-more">+{more}</span>}
      </span>
    </span>
  );
}

function lonelyUnfilled(leg: LegRow): LegRowAccount | null {
  return leg.accounts.length === 1 && nothingFilled(leg) ? leg.accounts[0] : null;
}

function PriceCell({ leg, now }: { leg: LegRow; now: number }) {
  if (lonelyUnfilled(leg)) return <span className="muted">—</span>;
  if (leg.final) {
    const only = leg.accounts.length === 1 ? leg.accounts[0] : null;
    const own = only && only.exit_avg !== null ? only : null;
    return (
      <span className="lt-stack" title={own ? `Exit fill in ${own.label}; reference ${formatPrice(leg.exit_price)}` : "Reference exit price"}>
        <span>
          {!own && leg.accounts.length > 1 && <span className="lt-ref">ref</span>}
          {formatPrice(own ? own.exit_avg : leg.exit_price)}
        </span>
        <Clock value={own ? accountExitAt(leg, own) : leg.exit_at} />
      </span>
    );
  }
  const noPrice = leg.no_price_since_ms ? (
    <span
      className="lt-flag"
      data-tone="warn"
      title="The leg handler has had no price for this instrument: the stop, target and trailing here are frozen; broker stop orders still work"
    >
      no price {Math.max(0, Math.round((now - leg.no_price_since_ms) / 1000))}s
    </span>
  ) : null;
  if (leg.mark === null) return noPrice ?? <span className="muted">—</span>;
  const stale = leg.mark_at_ms !== null && now - leg.mark_at_ms > STALE_MS;
  const source = leg.mark_live ? "Last tick" : "Latest closed minute";
  return (
    <span className="lt-stack" title={`${source}${leg.mark_at_ms ? ` · ${formatClockFull(leg.mark_at_ms)}` : ""}`}>
      <span>
        {formatPrice(leg.mark)}
        <span className="lt-src" data-live={leg.mark_live || undefined} data-stale={stale || undefined} aria-label={source} />
      </span>
      {noPrice ?? <span className="clock">{leg.mark_live ? "tick" : "1m close"}</span>}
    </span>
  );
}

function EntryCell({ leg }: { leg: LegRow }) {
  if (lonelyUnfilled(leg)) return <span className="muted">—</span>;
  const only = leg.accounts.length === 1 ? leg.accounts[0] : null;
  if (only && only.entry_avg !== null) {
    return (
      <span className="lt-stack" title={`Fill in ${only.label}; reference ${formatPrice(leg.entry_price)}`}>
        <span>{formatPrice(only.entry_avg)}</span>
        <Clock value={accountEntryAt(leg, only)} />
      </span>
    );
  }
  return (
    <span className="lt-stack" title="Reference entry: the signal price">
      <span>
        {leg.entry_price !== null && <span className="lt-ref">ref</span>}
        {formatPrice(leg.entry_price)}
      </span>
      <Clock value={leg.entry_at} />
    </span>
  );
}

function unitText(unit: ReturnType<typeof legUnit>, count: number): string {
  return unit === "lots" ? (count === 1 ? "lot" : "lots") : unit === "contracts" ? "ct" : "sh";
}

function netText(net: number): string {
  return net === 0 ? "nothing" : `${net > 0 ? "BUY" : "SELL"} ${formatCount(Math.abs(net))}`;
}

function MismatchFlag({ account }: { account: LegRowAccount }) {
  const mismatch = account.broker_mismatch;
  if (!mismatch) return null;
  const average = mismatch.broker_avg !== null ? ` at ${formatPrice(mismatch.broker_avg)}` : "";
  return (
    <span
      className="lt-flag"
      data-tone="danger"
      title={`${account.label}: our legs hold ${netText(mismatch.legs_net)} of ${mismatch.symbol}, the broker shows ${netText(mismatch.broker_net)}${average}. If it was closed at the broker, use Mark flat on this account.`}
    >
      broker differs
    </span>
  );
}

function AccountLine({
  leg,
  account,
  onChanged,
}: {
  leg: LegRow;
  account: LegRowAccount;
  onChanged: (leg?: LegOut) => void;
}) {
  const unit = legUnit(leg);
  const currency = legCurrency(leg);
  const held = heldLots(account);
  const status = accountStatus(account);
  const partial = held > 0 && held !== account.lots;
  return (
    <>
      <div className="lt-row lt-acc" role="row" data-final={leg.final || undefined} data-status={account.status}>
        <span role="cell" className="lt-c-name">
          <span className="lt-acc-name" title={`${account.label}: ${account.multiplier}× strategy lots`}>
            {account.broker ? <BrokerMark broker={account.broker} size="sm" /> : <span className="lt-acc-paper">P</span>}
            <span className="lt-acc-label">{account.label}</span>
            {account.multiplier !== 1 && <span className="lt-tag">{account.multiplier}×</span>}
          </span>
        </span>
        <span
          role="cell"
          className="lt-c-qty"
          title={partial ? `${formatCount(held)} of ${formatCount(account.lots)} open` : undefined}
        >
          {formatCount(partial ? held : account.lots)}
          {partial && <span className="lt-unit">/{formatCount(account.lots)}</span>}
          <span className="lt-unit">{unitText(unit, account.lots)}</span>
        </span>
        <span role="cell" className="lt-c-num" data-label="Entry">
          {account.entered > 0 ? (
            <span className="lt-stack" title={`Entered ${formatCount(account.entered)} at an average of ${formatPrice(account.entry_avg)}`}>
              <span>
                {account.entered < account.lots && `${formatCount(account.entered)} @ `}
                {formatPrice(account.entry_avg)}
              </span>
              <Clock value={accountEntryAt(leg, account)} />
            </span>
          ) : (
            <span className="muted">—</span>
          )}
        </span>
        <span role="cell" className="lt-c-num" data-label="Exit">
          {account.exited > 0 ? (
            <span className="lt-stack" title={`Exited ${formatCount(account.exited)} at an average of ${formatPrice(account.exit_avg)}`}>
              <span>
                {account.exited < account.entered && `${formatCount(account.exited)} @ `}
                {formatPrice(account.exit_avg)}
              </span>
              <Clock value={accountExitAt(leg, account)} />
            </span>
          ) : null}
        </span>
        <span role="cell" className="lt-c-levels" />
        <span role="cell" className="lt-c-num lt-c-pnl">
          <Pnl value={accountPnl(leg, account)} currency={currency} />
        </span>
        <span role="cell" className="lt-c-state">
          <StatusPill tone={status.tone}>{status.label}</StatusPill>
          <MismatchFlag account={account} />
        </span>
        <span role="cell" className="lt-c-acts">
          <AccountActions leg={leg} account={account} onDone={(updated) => onChanged(updated)} />
        </span>
      </div>
      {account.error && (held > 0 || account.status === "failed" || account.status === "exit_failed") && (
        <p className="lt-acc-error" role="note">
          <BrokerReason text={account.error} lead={`${account.label}: `} />
        </p>
      )}
    </>
  );
}

export function LegTable({
  legs,
  showStrategy = false,
  onChanged,
  limit,
  label = "Legs",
  sortId = "legs",
}: {
  legs: LegRow[];
  showStrategy?: boolean;
  onChanged: (leg?: LegOut) => void;
  limit?: number;
  label?: string;
  sortId?: string;
}) {
  const table = useSort(sortId, LEG_COLUMNS);
  const delta = useDeltaView();
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set());
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 15_000);
    return () => window.clearInterval(timer);
  }, []);
  const ordered = table.apply(sortLegs(legs));
  const shown = limit !== undefined ? ordered.slice(0, limit) : ordered;
  const toggle = (uid: string) =>
    setOpen((current) => {
      const next = new Set(current);
      if (next.has(uid)) next.delete(uid);
      else next.add(uid);
      return next;
    });

  return (
    <div className="lt" role="table" aria-label={label} data-strategy={showStrategy || undefined}>
      <div className="lt-head" role="row">
        <SortHeader as="span" table={table} column="name" className="lt-c-name">
          Instrument
        </SortHeader>
        <SortHeader as="span" table={table} column="qty" className="lt-c-qty">
          Qty
        </SortHeader>
        <SortHeader as="span" table={table} column="entry" className="lt-c-num" end title="One account: its fill. Several: the strategy's reference price">
          Entry
        </SortHeader>
        <SortHeader as="span" table={table} column="price" className="lt-c-num" end title="Last price; the exit price once closed">
          LTP · Exit
        </SortHeader>
        <span role="columnheader">SL · Target</span>
        <SortHeader as="span" table={table} column="pnl" className="lt-c-num" end title="Sum of the accounts' own fills">
          P&amp;L
        </SortHeader>
        <SortHeader as="span" table={table} column="state">
          State
        </SortHeader>
        <span role="columnheader" className="visually-hidden">
          Actions
        </span>
      </div>
      {shown.map((leg) => {
        const expanded = open.has(leg.uid);
        const unit = legUnit(leg);
        const currency = legCurrency(leg);
        const reason = exitReasonLabel(leg.exit_reason);
        const pnl = legPnl(leg);
        const booked = legMoney(leg).booked;
        const split = leg.accounts.length > 1 && leg.state !== "WT";
        const lone = split ? null : lonelyUnfilled(leg);
        const loneStatus = lone ? accountStatus(lone) : null;
        return (
          <div key={leg.uid} className="lt-group" data-open={expanded || undefined} data-split={split || undefined}>
            <div
              className="lt-row"
              role="row"
              data-final={leg.final || undefined}
              data-attention={needsAttention(leg) || undefined}
              onClick={() => toggle(leg.uid)}
            >
              <span role="cell" className="lt-c-name">
                <button
                  type="button"
                  className="lt-toggle"
                  aria-expanded={expanded}
                  aria-label={`${expanded ? "Hide" : "Show"} details of ${leg.display}`}
                  onClick={(event) => {
                    event.stopPropagation();
                    toggle(leg.uid);
                  }}
                >
                  <ChevronIcon size={14} />
                </button>
                <span className="lt-name">
                  <span className="lt-title" title={`${leg.display} · ${leg.symbol}`}>
                    {leg.display}
                  </span>
                  <span className="lt-sub">
                    {showStrategy && (
                      <Link href={`/strategies/${leg.strategy_id}`} onClick={(event) => event.stopPropagation()}>
                        {leg.strategy_name}
                      </Link>
                    )}
                    <span title="Leg name in the code">{leg.name}</span>
                    {leg.mode !== "live" && <ModeBadge mode={leg.mode} />}
                    {leg.cycle > 1 && <span className="lt-tag">C{leg.cycle}</span>}
                    {leg.reentry_frozen && <span className="lt-tag" title="Re-entry stopped by hand">no re-entry</span>}
                  </span>
                </span>
              </span>
              <span role="cell" className="lt-c-qty" title={unit === "lots" ? `${formatCount(leg.qty)} qty` : unit === "contracts" ? coinsText(leg as LegOut, leg.lots) : undefined}>
                <span className={leg.side === "buy" ? "lt-side lt-buy" : "lt-side lt-sell"}>{leg.side === "buy" ? "B" : "S"}</span>
                {!leg.final && leg.state !== "WT" && leg.open_lots !== leg.lots ? `${formatCount(leg.open_lots)}/${formatCount(leg.lots)}` : formatCount(leg.lots)}
                <span className="lt-unit">{unitText(unit, leg.lots)}</span>
              </span>
              <span role="cell" className="lt-c-num" data-label="Entry">
                <EntryCell leg={leg} />
              </span>
              <span role="cell" className="lt-c-num" data-label={leg.final ? "Exit" : "LTP"}>
                <PriceCell leg={leg} now={now} />
              </span>
              <span role="cell" className="lt-c-levels">
                <LevelsCell leg={leg} />
              </span>
              <span
                role="cell"
                className="lt-c-num lt-c-pnl"
                title={
                  split
                    ? `Sum of ${leg.accounts.length} accounts' own fills. On the reference prices: ${formatAmountIn(shownPnl(leg.pnl, currency, delta).value, shownCurrency(currency, delta))}`
                    : undefined
                }
              >
                <strong>
                  <Pnl value={pnl} currency={currency} />
                </strong>
                {!leg.final && booked !== 0 && (
                  <span className="clock">
                    booked <Pnl value={booked} currency={currency} />
                  </span>
                )}
              </span>
              {loneStatus ? (
                <span role="cell" className="lt-c-state">
                  <StatusPill tone={loneStatus.tone}>{loneStatus.label}</StatusPill>
                </span>
              ) : (
                <span role="cell" className="lt-c-state" title={reason ?? undefined}>
                  <PhaseBadge leg={leg} />
                  {!split && leg.accounts[0] && <MismatchFlag account={leg.accounts[0]} />}
                  {reason && <span className="lt-reason">{reason}</span>}
                </span>
              )}
              <span role="cell" className="lt-c-acts">
                <LegRowActions leg={leg} onDone={(updated) => onChanged(updated)} />
              </span>
            </div>
            {lone?.error && (
              <p className="lt-acc-error" role="note">
                <BrokerReason text={lone.error} lead={`${lone.label}: `} />
              </p>
            )}
            {split && (
              <div className="lt-accs" role="rowgroup" aria-label={`Accounts of ${leg.display}`}>
                {leg.accounts.map((account) => (
                  <AccountLine key={account.account_id} leg={leg} account={account} onChanged={onChanged} />
                ))}
              </div>
            )}
            {expanded && <LegDetailPanel leg={leg} accountRows={!split} />}
          </div>
        );
      })}
    </div>
  );
}
