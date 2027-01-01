"use client";

import Link from "next/link";
import { useCallback, useState, type MouseEvent } from "react";

import {
  api,
  toApiError,
  type AccountFunds,
  type MonitorAccount,
  type MonitorStrategy,
  type MonitorSummary,
  type MoneyByCurrency,
} from "@/lib/api";
import { formatTime } from "@/lib/format";
import { mergedMoney } from "@/lib/display-currency";
import { formatMoney, formatShortMoney, moneyEntries, shownMoney } from "@/lib/monitor";
import { useApi } from "@/lib/use-api";

import { AccountBookDialog, type BookAccount, type BookKind } from "./account-book";
import { AccountDetail } from "./account-detail";
import { LIMIT_NAMES } from "./account-limits";
import { AccountFinder } from "./account-finder";
import { BrokerMark } from "./broker-mark";
import { ConnDialog } from "./conn-dialog";
import {
  Amount,
  ExitPreview,
  exitOutcome,
  MoneyList,
  plural,
  type ConfirmSpec,
  type ExitReply,
  type Outcome,
} from "./dashboard-kit";
import { fundsProblem, staleFunds, useDeltaView, useShownFunds } from "./funds";
import { ListIcon, PinIcon, PnlIcon, PositionsIcon, PowerIcon } from "./icons";
import { MtmButton } from "./mtm-dialog";
import { activeOn, activeText, activityOf, waitingTitle, type Activity } from "./strategy-status";

type FundsView = {
  available: string | null;
  used: string | null;
  availableTitle: string | null;
  usedTitle: string | null;
  asOf: string | null;
};

function sum(values: (string | null)[]): number | null {
  const numbers = values
    .filter((value): value is string => value !== null && value !== "")
    .map(Number)
    .filter(Number.isFinite);
  return numbers.length ? numbers.reduce((total, value) => total + value, 0) : null;
}

function fundsView(funds: AccountFunds | undefined): FundsView {
  if (!funds) return { available: null, used: null, availableTitle: null, usedTitle: null, asOf: null };
  const stale = staleFunds(funds);
  if (funds.state !== "ok" && !stale) {
    const reason =
      funds.state === "logged_out" || funds.state === "expired"
        ? "Not logged in"
        : fundsProblem(funds) || "Unavailable";
    return { available: null, used: null, availableTitle: reason, usedTitle: reason, asOf: null };
  }
  const currency = funds.rows.some((row) => row.currency === "USD") ? "USD" : "INR";
  const rows = funds.rows.filter((row) => row.currency === currency);
  const available = sum(rows.map((row) => row.available_margin));
  const used = sum(rows.map((row) => row.used_margin));
  const note = stale
    ? stale.title
    : `${funds.note ? `${funds.note} ` : ""}Fetched ${formatTime(funds.fetched_at)} IST`;
  const exact = (value: number | null) =>
    value === null ? note : `${formatMoney(value, currency, false)}\n${note}`;
  return {
    available: available === null ? null : formatShortMoney(available, currency),
    used: used === null ? null : formatShortMoney(used, currency),
    availableTitle: exact(available),
    usedTitle: exact(used),
    asOf: stale?.asOf ?? null,
  };
}

type EntryTarget = { strategy: MonitorStrategy; only: boolean };

function entryTargets(account: MonitorAccount, strategies: MonitorStrategy[]): EntryTarget[] {
  return strategies
    .filter((strategy) => strategy.running)
    .filter((strategy) =>
      strategy.accounts.some((link) => link.account_id === account.account_id && link.linked && link.enabled),
    )
    .map((strategy) => ({
      strategy,
      only: !strategy.accounts.some((link) => link.account_id !== account.account_id && link.linked && link.enabled),
    }))
    .sort((a, b) => a.strategy.name.localeCompare(b.strategy.name));
}

async function stopEntries(account: MonitorAccount, targets: EntryTarget[]): Promise<string[]> {
  const results = await Promise.allSettled(
    targets.map(({ strategy, only }) =>
      only
        ? strategy.entries_paused
          ? Promise.resolve(null)
          : api(`/strategies/${strategy.id}/entries`, { body: { paused: true } })
        : api(`/strategies/${strategy.id}/accounts/${account.account_id}`, {
            method: "PATCH",
            body: { enabled: false },
          }),
    ),
  );
  return results.map((result, index) => {
    const { strategy, only } = targets[index];
    if (result.status === "rejected")
      return `Failed: ${strategy.name}: new entries not stopped: ${toApiError(result.reason, "no reply").message}`;
    if (only && strategy.entries_paused) return `Entries already paused: ${strategy.name}`;
    if (only) return `Entries paused: ${strategy.name} (${account.label} is its only account)`;
    return `No new entries on ${account.label}: ${strategy.name}`;
  });
}

function ordersSpec(account: MonitorAccount, strategies: MonitorStrategy[]): ConfirmSpec {
  const active = activeOn(account.account_id, strategies);
  const names = active.map((strategy) => strategy.name).join(", ");
  const count = activeText(active.length, activityOf(active));
  if (account.disabled)
    return {
      title: `Turn on orders for ${account.label}?`,
      lines: [
        <>
          Volrix places orders on <strong>{account.label}</strong> again.
        </>,
        <span key="active" className="db-muted">
          {active.length > 0
            ? `${count} can enter here again: ${names}.`
            : "No active strategy uses this account right now."}
        </span>,
      ],
      confirm: "Turn on orders",
      run: async () => {
        await api(`/accounts/${account.account_id}/enable`, { method: "POST" });
        return { text: `Orders are on for ${account.label}.` };
      },
    };
  return {
    title: `Turn off orders for ${account.label}?`,
    danger: true,
    lines: [
      <>
        <strong>{account.label}</strong> stays logged in, but every order for it is refused until you turn orders on
        again.
      </>,
      <span key="active" className="db-muted">
        {active.length > 0
          ? `${count} can't place orders here meanwhile: ${names}.`
          : "No active strategy uses this account right now."}
      </span>,
    ],
    confirm: "Turn off orders",
    run: async () => {
      await api(`/accounts/${account.account_id}/disable`, { method: "POST" });
      return { text: `Orders are off for ${account.label}.` };
    },
  };
}

function squareoffSpec(account: MonitorAccount, strategies: MonitorStrategy[]): ConfirmSpec {
  const paper = account.mode === "paper";
  const targets = entryTargets(account, strategies);
  const paused = targets.filter((target) => target.only).length;
  return {
    title: `Square off ${account.label}?`,
    danger: !paper,
    lines: [
      <>
        Exit {plural(account.open_legs, "open leg")} on <strong>{account.label}</strong> with{" "}
        {paper ? "simulated market fills" : "market orders (real orders)"}:
      </>,
      <ExitPreview key="legs" accountId={account.account_id} />,
      targets.length > 0 ? (
        <span key="rest" className="db-muted">
          {plural(targets.length, "running strategy", "running strategies")} can enter here again after the exits:{" "}
          {targets.map((target) => target.strategy.name).join(", ")}. Other accounts aren&apos;t touched.
        </span>
      ) : (
        <span key="rest" className="db-muted">
          No running strategy takes new entries on {account.label}. Other accounts aren&apos;t touched.
        </span>
      ),
    ],
    option:
      targets.length > 0
        ? {
            label: "Also stop new entries on this account",
            initial: true,
            hint:
              paused === targets.length
                ? targets.length === 1
                  ? `${account.label} is its only account, so its new entries get paused before the exits.`
                  : `${account.label} is their only account, so new entries get paused on all ${targets.length} before the exits.`
                : paused === 0
                  ? `Turns entries off on ${account.label} for ${plural(targets.length, "strategy", "strategies")} before the exits; their other accounts keep trading.`
                  : `Turns entries off on ${account.label} before the exits; ${paused} with no other account get new entries paused instead.`,
          }
        : undefined,
    confirm: (stop) => (stop && targets.length > 0 ? `Stop entries and square off` : `Square off ${account.label}`),
    run: async (stop) => {
      const changes = stop && targets.length > 0 ? await stopEntries(account, targets) : [];
      const refused = changes.filter((line) => line.startsWith("Failed")).length;
      let outcome: Outcome;
      try {
        outcome = exitOutcome(
          await api<ExitReply>(`/accounts/${account.account_id}/squareoff`, { method: "POST" }),
          `Square off ${account.label}`,
          new Map([[account.account_id, account.label]]),
        );
      } catch (reason) {
        if (changes.length === 0) throw reason;
        outcome = {
          text: `Square off ${account.label} didn't go through: ${toApiError(reason).message}`,
          failed: true,
        };
      }
      const entries = changes.length
        ? refused
          ? ` New entries not stopped on ${refused} of ${plural(changes.length, "strategy", "strategies")}.`
          : ` New entries stopped on ${plural(changes.length, "strategy", "strategies")}.`
        : "";
      return {
        text: `${outcome.text}${entries}`,
        failed: Boolean(outcome.failed) || refused > 0,
        lines: [
          ...changes.filter((line) => line.startsWith("Failed")),
          ...(outcome.lines ?? []),
          ...changes.filter((line) => !line.startsWith("Failed")),
        ],
      };
    },
  };
}

function ActivityStats({ activity, compact = false }: { activity: Activity; compact?: boolean }) {
  const { running, waiting } = activity;
  const more = compact && running.length > 0 && waiting.length > 0;
  const runningTitle = running.map((strategy) => strategy.name).join("\n") || "No strategy is trading right now";
  return (
    <>
      {(!compact || running.length > 0 || waiting.length === 0) && (
        <div title={more ? `${runningTitle}\n\nWaiting:\n${waitingTitle(waiting)}` : runningTitle}>
          <dt>Running</dt>
          <dd>
            {running.length}
            {more && (
              <small className="db-waiting-count" aria-label={`${waiting.length} waiting`}>
                {" "}
                +{waiting.length}
              </small>
            )}
          </dd>
        </div>
      )}
      {waiting.length > 0 && !more && (
        <div title={waitingTitle(waiting)}>
          <dt>Waiting</dt>
          <dd>{waiting.length}</dd>
        </div>
      )}
    </>
  );
}

function stop(event: MouseEvent) {
  event.stopPropagation();
}

type Pins = { account_ids: number[] };

function usePins() {
  const { data, setData } = useApi<Pins>("/monitor/pins");
  const pinned = data?.account_ids ?? [];
  const toggle = useCallback(
    (accountId: number) => {
      const before = data?.account_ids ?? [];
      const next = before.includes(accountId) ? before.filter((id) => id !== accountId) : [...before, accountId];
      setData({ account_ids: next });
      api<Pins>("/monitor/pins", { method: "PUT", body: { account_ids: next } }).then(setData, () =>
        setData({ account_ids: before }),
      );
    },
    [data, setData],
  );
  return { pinned, toggle };
}

function AccountCard({
  account,
  funds,
  strategies,
  selected,
  pinned,
  onSelect,
  onAsk,
  onBook,
  onTogglePin,
  onOpen,
}: {
  account: MonitorAccount;
  funds: AccountFunds | undefined;
  strategies: MonitorStrategy[];
  selected: boolean;
  pinned: boolean;
  onSelect: () => void;
  onAsk: (spec: ConfirmSpec) => void;
  onBook: (kind: BookKind) => void;
  onTogglePin: () => void;
  onOpen: () => void;
}) {
  const paper = account.mode === "paper";
  const money = fundsView(funds);
  const activity = activityOf(activeOn(account.account_id, strategies));
  const fullName = account.broker_name !== account.label ? `${account.label} · ${account.broker_name}` : account.label;
  return (
    <article
      id={`db-account-${account.account_id}`}
      className="db-account"
      data-paper={paper || undefined}
      data-pinned={pinned || undefined}
      data-disabled={account.disabled || undefined}
      data-out={!account.logged_in || undefined}
      data-selected={selected || undefined}
      onClick={(event) => {
        if ((event.target as HTMLElement).closest("a, button, dialog")) return;
        onSelect();
      }}
    >
      <header className="db-account-head">
        <button
          type="button"
          className="db-account-open"
          title={paper ? "Paper account details" : `${fullName} · details and settings`}
          aria-label={`Open ${account.label}'s details`}
          onClick={onOpen}
        >
          <BrokerMark broker={account.broker ?? "paper"} size="sm" />
        </button>
        <span className="db-account-name">
          <button type="button" className="db-account-select" title={fullName} onClick={onOpen}>
            {account.label}
          </button>
          {account.disabled ? (
            <span className="db-orders-off" title="Logged in as usual, but places no orders until you turn them on">
              Orders off
            </span>
          ) : account.limit_hit ? (
            <span
              className="db-orders-off"
              title={`It hit its ${LIMIT_NAMES[account.limit_hit]}: strategy positions are closed and no strategy can enter here for the rest of the day`}
            >
              {account.limit_hit === "max_loss" ? "Max loss hit" : "Max target hit"}
            </span>
          ) : (
            (paper || account.broker_name !== account.label) && (
              <span className="db-muted" title={paper ? "Simulated" : account.broker_name}>
                {paper ? "Simulated" : account.broker_name}
              </span>
            )
          )}
        </span>
        <button
          type="button"
          className="db-pin"
          aria-pressed={pinned}
          aria-label={pinned ? `Unpin ${account.label}` : `Pin ${account.label} to the front`}
          title={pinned ? "Pinned · click to unpin" : "Pin to the front"}
          onClick={onTogglePin}
        >
          <PinIcon size={13} filled={pinned} />
        </button>
        {paper ? (
          <span className="db-tag">Paper</span>
        ) : account.logged_in ? (
          <span className="db-state" data-tone="ok" title="Logged in">
            <span className="db-dot" />
            Logged in
          </span>
        ) : (
          <Link className="db-state" data-tone="warn" href={`/connections/brokers/${account.account_id}`}>
            <span className="db-dot" />
            Log in
          </Link>
        )}
      </header>
      <div className="db-account-pnl">
        <MtmButton
          className="mtm-figure"
          label={`MTM chart of ${account.label}`}
          open={{ specs: [{ kind: "account", accountId: account.account_id }], mode: paper ? "paper" : "live" }}
        >
          <MoneyList money={account.money} empty={formatMoney(0, "INR")} />
          <PnlIcon size={13} />
        </MtmButton>
      </div>
      <dl className="db-account-stats">
        <div>
          <dt>Open legs</dt>
          <dd>{account.open_legs}</dd>
        </div>
        <ActivityStats activity={activity} compact={!paper} />
        {!paper && (
          <div title={money.availableTitle ?? undefined}>
            <dt>Available</dt>
            <dd data-stale={money.asOf ? true : undefined}>
              {money.available ?? "—"}
              {money.asOf && <span className="db-asof">{money.asOf}</span>}
            </dd>
          </div>
        )}
        {!paper && money.used !== null && (
          <div title={money.usedTitle ?? undefined}>
            <dt>Used</dt>
            <dd data-stale={money.asOf ? true : undefined}>{money.used}</dd>
          </div>
        )}
      </dl>
      <footer className="db-account-foot" onClick={stop}>
        <span className="db-account-books">
          <button
            type="button"
            className="db-mini-button"
            title={paper ? "Simulated orders on the Paper account" : `${account.label}'s order book, read from the broker now`}
            onClick={() => onBook("orders")}
          >
            <ListIcon size={13} />
            <span className="db-mini-label">Orders</span>
          </button>
          <button
            type="button"
            className="db-mini-button"
            title={paper ? "Simulated positions on the Paper account" : `${account.label}'s positions, read from the broker now`}
            onClick={() => onBook("positions")}
          >
            <PositionsIcon size={13} />
            <span className="db-mini-label">Positions</span>
          </button>
          {!paper && (
            <button
              type="button"
              className="db-mini-button db-orders-toggle"
              aria-pressed={!account.disabled}
              data-off={account.disabled || undefined}
              title={
                account.disabled
                  ? `Orders are off for ${account.label}. Click to turn them on`
                  : `Orders are on for ${account.label}. Click to turn them off`
              }
              aria-label={account.disabled ? `Turn on orders for ${account.label}` : `Turn off orders for ${account.label}`}
              onClick={() => onAsk(ordersSpec(account, strategies))}
            >
              <PowerIcon size={13} />
            </button>
          )}
        </span>
        <button
          type="button"
          className="db-link-button"
          data-tone="danger"
          disabled={account.open_legs === 0}
          title={account.open_legs > 0 ? `Exit ${plural(account.open_legs, "open leg")} on ${account.label}` : "Nothing open"}
          onClick={() => onAsk(squareoffSpec(account, strategies))}
        >
          Square off
        </button>
      </footer>
    </article>
  );
}

function TotalCard({
  accounts,
  money,
  strategies,
  selected,
  onSelect,
}: {
  accounts: MonitorAccount[];
  money: MoneyByCurrency;
  strategies: MonitorStrategy[];
  selected: boolean;
  onSelect: () => void;
}) {
  const live = accounts.filter((account) => account.mode === "live");
  const openLegs = live.reduce((sum, account) => sum + account.open_legs, 0);
  const activity = activityOf(strategies.filter((strategy) => strategy.running && strategy.mode === "live"));
  const loggedIn = live.filter((account) => account.logged_in).length;
  const delta = useDeltaView();
  const entries = moneyEntries(mergedMoney(money, delta)).map(
    ([currency, item]) => [currency, shownMoney(item, currency)] as const,
  );
  return (
    <article
      className="db-account db-total"
      data-selected={selected || undefined}
      onClick={(event) => {
        if ((event.target as HTMLElement).closest("a, button, dialog")) return;
        onSelect();
      }}
    >
      <header className="db-account-head">
        <span className="db-total-mark" aria-hidden="true">
          Σ
        </span>
        <span className="db-account-name">
          <button
            type="button"
            className="db-account-select"
            aria-pressed={selected}
            title="Show every account"
            onClick={onSelect}
          >
            All live accounts
          </button>
          <span className="db-muted">P&amp;L today</span>
        </span>
        <span className="db-live-tag">Live</span>
      </header>
      <div className="db-account-pnl">
        <MtmButton className="mtm-figure" label="Open the live MTM chart" open={{ mode: "live" }}>
          <MoneyList money={money} empty={formatMoney(0, "INR")} />
          <PnlIcon size={13} />
        </MtmButton>
      </div>
      <p className="db-total-split">
        {entries.length === 0
          ? "No live trades today"
          : entries.map(([currency, item]) => (
              <span key={currency}>
                Open <Amount value={item.open} currency={currency} /> · Booked{" "}
                <Amount value={item.booked} currency={currency} />
              </span>
            ))}
      </p>
      <dl className="db-account-stats">
        <div>
          <dt>Open legs</dt>
          <dd>{openLegs}</dd>
        </div>
        <ActivityStats activity={activity} />
        <div>
          <dt>Logged in</dt>
          <dd>
            {loggedIn}
            <span className="db-muted">/{live.length}</span>
          </dd>
        </div>
      </dl>
    </article>
  );
}

export function Accounts({
  accounts,
  strategies,
  totals,
  funds,
  selected,
  onSelect,
  onAsk,
}: {
  accounts: MonitorAccount[];
  strategies: MonitorStrategy[];
  totals: MonitorSummary["totals"];
  funds: AccountFunds[] | undefined;
  selected: number | null;
  onSelect: (accountId: number | null) => void;
  onAsk: (spec: ConfirmSpec) => void;
}) {
  const [book, setBook] = useState<{ account: BookAccount; kind: BookKind } | null>(null);
  const [detail, setDetail] = useState<number | null>(null);
  const { pinned, toggle } = usePins();
  const pinRank = (account: MonitorAccount) => {
    const index = pinned.indexOf(account.account_id);
    return index === -1 ? pinned.length : index;
  };
  const order = (account: MonitorAccount) =>
    (account.mode === "paper" ? 4 : 0) + (account.logged_in ? 0 : -1) + (account.open_legs > 0 ? 0 : 2);
  const sorted = [...accounts].sort(
    (a, b) => pinRank(a) - pinRank(b) || order(a) - order(b) || a.label.localeCompare(b.label),
  );
  const shown = useShownFunds();
  const reveal = (accountId: number) => {
    onSelect(accountId);
    window.requestAnimationFrame(() =>
      document
        .getElementById(`db-account-${accountId}`)
        ?.scrollIntoView({ behavior: "smooth", block: "nearest", inline: "nearest" }),
    );
  };
  return (
    <section className="db-section db-account-section" aria-labelledby="db-accounts">
      <div className="db-section-head">
        <span className="db-section-lead">
          <h2 id="db-accounts" className="db-section-title">
            Accounts
          </h2>
          {sorted.length > 0 && (
            <AccountFinder
              accounts={sorted}
              strategies={strategies}
              pinned={pinned}
              selected={selected}
              onTogglePin={toggle}
              onPick={reveal}
            />
          )}
        </span>
      </div>
      <div className="db-accounts">
        <TotalCard
          accounts={accounts}
          money={totals.live}
          strategies={strategies}
          selected={selected === null}
          onSelect={() => onSelect(null)}
        />
        {sorted.map((account) => (
          <AccountCard
            key={account.account_id}
            account={account}
            funds={shown(funds?.find((item) => item.account_id === account.account_id))}
            strategies={strategies}
            selected={selected === account.account_id}
            pinned={pinned.includes(account.account_id)}
            onTogglePin={() => toggle(account.account_id)}
            onOpen={() => setDetail(account.account_id)}
            onSelect={() => onSelect(selected === account.account_id ? null : account.account_id)}
            onAsk={onAsk}
            onBook={(kind) =>
              setBook({
                kind,
                account: {
                  id: account.account_id,
                  label: account.label,
                  broker: account.broker,
                  paper: account.mode === "paper",
                },
              })
            }
          />
        ))}
      </div>
      {sorted.length === 0 && (
        <p className="db-quiet">
          No account runs a strategy yet. <Link href="/connections/brokers">Connections →</Link>
        </p>
      )}
      {book && <AccountBookDialog account={book.account} kind={book.kind} onClose={() => setBook(null)} />}
      {detail !== null && (
        <ConnDialog label="Broker account" size="lg" onClose={() => setDetail(null)}>
          <AccountDetail key={detail} accountId={detail} onChange={() => undefined} onDeleted={() => setDetail(null)} />
        </ConnDialog>
      )}
    </section>
  );
}
