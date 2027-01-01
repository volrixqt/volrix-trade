"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { api, type Account, type AccountFunds, type MoneyByCurrency, type MonitorStrategy } from "@/lib/api";
import { mergedMoney } from "@/lib/display-currency";
import { pnlClass } from "@/lib/format";
import {
  PNL_VIEW_NAMES,
  formatCompactMoney,
  formatMoney,
  moneyEntries,
  shownMoney,
  usePnlView,
  useShownMonitor,
} from "@/lib/monitor";
import { usePolling } from "@/lib/use-polling";

import { BrokerMark } from "./broker-mark";
import { PnlViewButton } from "./dashboard-kit";
import { convertedRate, hasFunds, rateText, staleFunds, useDeltaView, useShownFunds } from "./funds";
import { AccountsIcon, PositionsIcon, WalletIcon } from "./icons";
import { activeOn, activityOf } from "./strategy-status";

const full = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });

function rupees(value: number): string {
  return `${value < 0 ? "−" : ""}₹${full.format(Math.abs(value))}`;
}

export const isPaper = (broker: string) => broker === "paper";

function number(value: string | null | undefined): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function useLive<T>(path: string, every: number) {
  const [data, setData] = useState<T | null>(null);
  const [failed, setFailed] = useState(false);
  const load = useCallback(() => {
    api<T>(path).then(
      (result) => {
        setData(result);
        setFailed(false);
      },
      () => setFailed(true),
    );
  }, [path]);
  useEffect(() => {
    load();
  }, [load]);
  usePolling(load, every);
  return { data, failed, reload: load };
}

function Panel({
  label,
  icon,
  value,
  tone,
  title,
  heading,
  footer,
  children,
}: {
  label: string;
  icon: ReactNode;
  value: ReactNode;
  tone?: "ok" | "warn" | "up" | "down";
  title: string;
  /** Shown instead of the title. */
  heading?: ReactNode;
  footer: ReactNode;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function away(event: MouseEvent) {
      if (box.current && !box.current.contains(event.target as Node)) setOpen(false);
    }
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  return (
    <div className="tb-pop" ref={box}>
      <button
        type="button"
        className="tb-chip"
        data-tone={tone}
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-label={label}
        title={label}
        onClick={() => setOpen(!open)}
      >
        {icon}
        <span className="tb-chip-value">{value}</span>
      </button>
      {open && (
        <div className="tb-panel" role="dialog" aria-label={title}>
          <div className="tb-panel-head">{heading ?? title}</div>
          <div className="tb-panel-body">{children}</div>
          <div className="tb-panel-foot" onClick={() => setOpen(false)}>
            {footer}
          </div>
        </div>
      )}
    </div>
  );
}

export function AccountsStatus() {
  const { data: all } = useLive<Account[]>("/accounts", 30_000);
  if (!all) return null;
  const data = all.filter((account) => !isPaper(account.broker));
  const live = data.filter((account) => account.session.status === "active").length;
  return (
    <Panel
      label={`${live} of ${data.length} broker accounts logged in`}
      icon={<AccountsIcon />}
      value={
        <>
          <span className="tb-dot" data-tone={live === data.length ? "ok" : "warn"} aria-hidden="true" />
          {live}/{data.length}
        </>
      }
      title="Broker accounts · Paper not counted"
      footer={<Link href="/connections/brokers">Manage connections →</Link>}
    >
      {data.length === 0 ? (
        <p className="tb-empty">No broker account yet.</p>
      ) : (
        <ul className="tb-list">
          {data.map((account) => {
            const active = account.session.status === "active";
            return (
              <li key={account.id}>
                <Link href={`/connections/brokers/${account.id}`} className="tb-row">
                  <BrokerMark broker={account.broker} size="sm" />
                  <span className="tb-row-main">
                    {account.label}
                    <span className="tb-row-meta">{account.broker_name}</span>
                  </span>
                  <span className="tb-row-side" data-tone={active ? "ok" : "warn"}>
                    {active ? "Logged in" : account.session.status === "expired" ? "Expired" : "Log in →"}
                  </span>
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </Panel>
  );
}

function available(account: AccountFunds, currency: string): number | null {
  const values = account.rows
    .filter((row) => row.currency === currency)
    .map((row) => number(row.available_margin))
    .filter((value): value is number => value !== null);
  return values.length ? values.reduce((sum, value) => sum + value, 0) : null;
}

function inINRTotal(account: AccountFunds): boolean {
  return hasFunds(account) && !isPaper(account.broker) && available(account, "USD") === null;
}

function repeatedLogins(accounts: AccountFunds[]): Map<number, string> {
  const first = new Map<string, string>();
  const repeats = new Map<number, string>();
  const freshFirst = [...accounts].sort((a, b) => Number(Boolean(staleFunds(a))) - Number(Boolean(staleFunds(b))));
  for (const account of freshFirst) {
    if (!account.client_id || !inINRTotal(account)) continue;
    const login = `${account.broker}:${account.client_id}`;
    const label = first.get(login);
    if (label === undefined) first.set(login, account.label);
    else repeats.set(account.account_id, label);
  }
  return repeats;
}

export function MarginStatus() {
  const { data: answer } = useLive<AccountFunds[]>("/funds", 60_000);
  const shown = useShownFunds();
  if (!answer || answer.length === 0) return null;
  const data = answer.map((account) => ({ account: shown(account) ?? account, from: account }));
  const repeats = repeatedLogins(data.map(({ account }) => account));
  const inTotal = (account: AccountFunds) => inINRTotal(account) && !repeats.has(account.account_id);
  const inr = data
    .filter(({ account }) => inTotal(account))
    .map(({ account }) => available(account, "INR"))
    .filter((value): value is number => value !== null);
  const total = inr.reduce((sum, value) => sum + value, 0);
  const converted = data.some(({ account, from }) => account !== from);
  const old = data.filter(({ account }) => inTotal(account) && staleFunds(account)).length;
  return (
    <Panel
      label={`Available INR margin ${rupees(total)}`}
      icon={<WalletIcon />}
      value={
        <>
          <span className="tb-unit">INR</span>
          <span className="tb-fixed">{inr.length ? formatCompactMoney(total, "INR", false) : "—"}</span>
        </>
      }
      title={converted ? "Available margin · in INR" : "Available margin · INR brokers"}
      footer={<Link href="/connections/brokers">Funds by account →</Link>}
    >
      {inr.length > 0 && (
        <div className="tb-totals">
          <div className="tb-total">
            <span className="tb-total-value">{rupees(total)}</span>
            <span className="tb-row-meta">
              INR total of {inr.length} logged-in live accounts
              {old > 0 && `, ${old} of them from the last read`}
            </span>
          </div>
        </div>
      )}
      <ul className="tb-list">
        {data.map(({ account, from }) => {
          const inrValue = available(account, "INR");
          const usdValue = available(account, "USD");
          const counted = inTotal(account);
          const repeat = repeats.get(account.account_id);
          const stale = staleFunds(account);
          const rate = account !== from ? convertedRate(from) : null;
          const dollars = rate !== null ? available(from, "USD") : null;
          return (
            <li key={account.account_id} className="tb-row">
              <BrokerMark broker={account.broker} size="sm" />
              <span className="tb-row-main">
                {account.label}
                <span className="tb-row-meta">
                  {account.broker_name}
                  {repeat !== undefined
                    ? ` · same login as ${repeat}, counted once`
                    : hasFunds(account) && !counted && " · not in the INR total"}
                  {stale && ` · ${stale.asOf}`}
                  {rate !== null &&
                    dollars !== null &&
                    ` · ${formatMoney(dollars, "USD", false)} at ${rateText(rate)}/$`}
                </span>
              </span>
              <span
                className="tb-row-side tb-num"
                data-tone={account.state === "ok" ? undefined : stale ? "muted" : "warn"}
                title={stale?.title}
              >
                {!hasFunds(account)
                  ? account.state === "logged_out" || account.state === "expired"
                    ? "Not logged in"
                    : "Unavailable"
                  : usdValue !== null
                    ? formatMoney(usdValue, "USD", false)
                    : inrValue !== null
                      ? rupees(inrValue)
                      : "—"}
              </span>
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}

function activityNote(accountId: number, strategies: MonitorStrategy[]): string {
  const { running, waiting } = activityOf(activeOn(accountId, strategies));
  return `${running.length} running${waiting.length ? ` · ${waiting.length} waiting` : ""}`;
}

export function PositionsStatus() {
  const { data, streaming, updatedAt, refresh } = useShownMonitor();
  const [pnlView] = usePnlView();
  usePolling(() => {
    if (updatedAt === null || Date.now() - updatedAt > 5000) refresh();
  }, 2500);
  const view = useDeltaView();
  if (!data) return null;
  const live = moneyEntries(mergedMoney(data.totals.live, view)).map(
    ([currency, item]) => [currency, shownMoney(item, currency)] as const,
  );
  const accounts = data.accounts.filter((account) => account.mode === "live");
  const paperAccounts = data.accounts.filter((account) => account.mode === "paper");
  const text = live.length
    ? live.map(([currency, item]) => formatMoney(item.total, currency)).join(" · ")
    : formatMoney(0, "INR");
  return (
    <Panel
      label={`Live ${PNL_VIEW_NAMES[pnlView]} ${text}`}
      icon={<PositionsIcon />}
      value={
        <span className="tb-pnl">
          {!streaming && <span className="tb-dot" data-tone="warn" aria-hidden="true" />}
          {live.length === 0 ? (
            <span className="pnl tb-fixed">{formatCompactMoney(0, "INR")}</span>
          ) : (
            live.map(([currency, item], index) => (
              <span key={currency} className="tb-pnl-item">
                {index > 0 && <span className="tb-pnl-sep">·</span>}
                <span className={`tb-fixed ${pnlClass(item.total)}`} title={formatMoney(item.total, currency)}>
                  {formatCompactMoney(item.total, currency)}
                </span>
              </span>
            ))
          )}
        </span>
      }
      title={`Live ${PNL_VIEW_NAMES[pnlView]}`}
      heading={<PnlViewButton prefix="Live " />}
      footer={<Link href="/">Open dashboard →</Link>}
    >
      <div className="tb-totals">
        {live.length === 0 ? (
          <p className="tb-empty">No live trades today.</p>
        ) : (
          live.map(([currency, item]) => (
            <div key={currency} className="tb-total">
              <span className={`tb-total-value ${pnlClass(item.total)}`}>
                {formatMoney(item.total, currency)}
                {item.stale && <span className="tb-stale" title="Some prices are stale" />}
              </span>
              <span className="tb-row-meta">
                Open {formatMoney(item.open, currency)} · Booked {formatMoney(item.booked, currency)}
              </span>
            </div>
          ))
        )}
      </div>
      <ul className="tb-list">
        {accounts.map((account) => (
          <li key={account.account_id}>
            <Link href="/" className="tb-row">
              <BrokerMark broker={account.broker ?? "paper"} size="sm" />
              <span className="tb-row-main">
                {account.label}
                <span className="tb-row-meta">
                  {account.logged_in
                    ? `${account.open_legs} open legs · ${activityNote(account.account_id, data.strategies)}`
                    : "Logged out"}
                </span>
              </span>
              <MoneySide money={account.money} />
            </Link>
          </li>
        ))}
        {paperAccounts.map((account) => (
          <li key={account.account_id}>
            <Link href="/" className="tb-row tb-row-paper">
              <BrokerMark broker="paper" size="sm" />
              <span className="tb-row-main">
                Paper
                <span className="tb-row-meta">Simulated · not in the total</span>
              </span>
              <MoneySide money={account.money} />
            </Link>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function MoneySide({ money }: { money: MoneyByCurrency }) {
  const view = useDeltaView();
  const entries = moneyEntries(mergedMoney(money, view)).map(([currency, item]) => [currency, shownMoney(item, currency)] as const);
  return (
    <span className="tb-row-side tb-num tb-money">
      {entries.length === 0
        ? "—"
        : entries.map(([currency, item]) => (
            <span key={currency} className={pnlClass(item.total)}>
              {formatMoney(item.total, currency)}
            </span>
          ))}
    </span>
  );
}
