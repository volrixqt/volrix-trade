"use client";

import Link from "next/link";
import { Fragment, useEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";

import {
  api,
  strategiesApi,
  toApiError,
  type LegOut,
  type LegRow,
  type MonitorStrategy,
  type MonitorStrategyAccount,
  type MoneyByCurrency,
} from "@/lib/api";
import { openOn } from "@/lib/fills";
import { PNL_VIEW_NAMES, usePnlView } from "@/lib/monitor";
import { useSort, type SortColumns } from "@/lib/use-sort";

import {
  ExitPreview,
  legExitOutcome,
  lotsText,
  MoneyList,
  multiplierTitle,
  plural,
  type ConfirmSpec,
  type Outcome,
} from "./dashboard-kit";
import { BrokerMark } from "./broker-mark";
import { PositionList } from "./dashboard-positions";
import { Floating } from "./floating";
import { useMtm } from "./mtm-dialog";
import { MultiplierEdit } from "./multiplier-edit";
import { ChevronIcon } from "./icons";
import { SortHeader } from "./sortable";
import { KIND_LABEL, kindOf } from "./strategy-badges";
import { StrategyLegs, useExpanded } from "./strategy-list";
import { ActionMenu, type MenuItem } from "./strategy-menu";
import { StrategyLink } from "./strategy-popup";

const STATES: Record<string, { label: string; tone: string }> = {
  starting: { label: "Starting", tone: "info" },
  running: { label: "Running", tone: "ok" },
  waiting: { label: "Waiting for market", tone: "idle" },
  stopping: { label: "Stopping", tone: "info" },
  stopped: { label: "Stopped", tone: "off" },
  finished: { label: "Finished", tone: "off" },
  crashed: { label: "Crashed", tone: "danger" },
};

export function strategyStatus(strategy: MonitorStrategy): { label: string; tone: string } {
  if (strategy.state === "crashed") return { label: "Crashed", tone: "danger" };
  if (strategy.running && strategy.entries_paused) return { label: "Entries paused", tone: "warn" };
  return STATES[strategy.state] ?? { label: strategy.state || "Never started", tone: "off" };
}

function rank(strategy: MonitorStrategy): number {
  if (strategy.state === "crashed" || strategy.attention > 0) return 0;
  const live = strategy.mode === "live";
  if (live && strategy.open_legs > 0) return 1;
  return (live ? 2 : 4) + (strategy.running ? 0 : 1);
}

function squareoffSpec(strategy: MonitorStrategy): ConfirmSpec {
  const live = strategy.mode === "live";
  const holding = strategy.accounts.filter((account) => account.open_lots > 0);
  const where = holding.map((account) => account.label).join(", ") || (live ? "its accounts" : "Paper");
  const canPause = strategy.running && !strategy.entries_paused;
  return {
    title: `Square off ${strategy.name}?`,
    danger: live,
    lines: [
      <>
        Exit {plural(strategy.open_legs, "open leg")} on <strong>{where}</strong> with{" "}
        {live ? "market orders (real orders)" : "simulated market fills"}:
      </>,
      <ExitPreview key="legs" strategyId={strategy.id} showStrategy={false} />,
      <span key="rest" className="db-muted">
        {strategy.running
          ? canPause
            ? "The strategy keeps running and can enter again, unless you also pause new entries."
            : "The strategy keeps running with new entries paused, so it won't enter again until you resume."
          : "The strategy isn't running, so it won't enter again."}{" "}
        Other strategies aren&apos;t touched.
      </span>,
    ],
    option: canPause
      ? { label: "Also pause new entries (exits, stops and targets stay active)", initial: true }
      : undefined,
    confirm: `Square off ${plural(strategy.open_legs, "leg")}`,
    run: async (pause) => {
      if (pause) await api(`/strategies/${strategy.id}/entries`, { body: { paused: true } });
      const result = await api<{ legs?: LegOut[] }>(`/strategies/${strategy.id}/squareoff`, { method: "POST" });
      const outcome = legExitOutcome(result.legs, strategy.name, strategy.open_legs);
      return {
        ...outcome,
        text: `${outcome.text} ${pause ? "New entries paused." : strategy.running ? "It can enter again." : ""}`.trim(),
      };
    },
  };
}

function realAccounts(strategy: MonitorStrategy): MonitorStrategyAccount[] {
  return strategy.accounts.filter((account) => account.enabled && account.linked !== false && account.broker !== "paper");
}

function startSpec(strategy: MonitorStrategy): ConfirmSpec {
  const real = realAccounts(strategy);
  const loggedOut = real.filter((account) => !account.logged_in);
  return {
    title: `Start ${strategy.name}?`,
    danger: real.length > 0,
    lines: [
      real.length > 0 ? (
        <>
          Starts trading <strong>real money</strong> on {real.map((account) => account.label).join(", ")}.
        </>
      ) : (
        <>Starts on the Paper account with simulated fills.</>
      ),
      loggedOut.length > 0 ? (
        <span key="out" className="db-muted">
          Logged out: {loggedOut.map((account) => account.label).join(", ")}. Orders there fail until you log in.
        </span>
      ) : null,
      <span key="when" className="db-muted">
        {strategy.autorun === false ? "Autorun is off: it runs this session, then stops." : "Autorun is on: it runs every trading day."}
      </span>,
    ].filter(Boolean),
    confirm: real.length > 0 ? "Start live" : "Start",
    run: async () => {
      await strategiesApi.start(strategy.id);
      return { text: `${strategy.name}: starting.` };
    },
  };
}

function stopSpec(strategy: MonitorStrategy): ConfirmSpec {
  const holding = strategy.open_legs > 0;
  return {
    title: `Stop ${strategy.name}?`,
    danger: holding,
    lines: [
      <>It stops reading candles and places no new entries.</>,
      <span key="legs" className="db-muted">
        {holding
          ? `${plural(strategy.open_legs, "open leg")} keep their stops and targets unless you also square them off.`
          : "It has no open legs."}
      </span>,
    ],
    option: holding ? { label: `Also square off ${plural(strategy.open_legs, "open leg")} at market`, initial: false } : undefined,
    confirm: (squareoff) => (squareoff ? "Stop and square off" : "Stop"),
    run: async (squareoff) => {
      await strategiesApi.stop(strategy.id, squareoff);
      return { text: `${strategy.name}: stopping${squareoff ? " and squaring off" : ""}.` };
    },
  };
}

function accountExitSpec(strategy: MonitorStrategy, account: MonitorStrategyAccount): ConfirmSpec {
  const live = account.broker !== "paper";
  return {
    title: `Exit ${strategy.name} on ${account.label}?`,
    danger: live,
    lines: [
      <>
        Exits {lotsText(account.open_lots)} on <strong>{account.label}</strong> with{" "}
        {live ? "market orders (real orders)" : "simulated market fills"}. Other accounts keep their legs; the strategy
        keeps running.
      </>,
    ],
    confirm: `Exit on ${account.label}`,
    run: async () => {
      const result = await api<{ sent: number; requested: number; failed: { error: string }[] }>(
        `/strategies/${strategy.id}/accounts/${account.account_id}/squareoff`,
        { method: "POST" },
      );
      return {
        text: `${account.label}: exit sent for ${result.sent} of ${plural(result.requested, "leg")}.`,
        failed: result.failed.length > 0,
        lines: result.failed.map((item) => item.error),
      };
    },
  };
}

function useStrategyMenu(
  strategy: MonitorStrategy,
  onAsk: (spec: ConfirmSpec) => void,
  onDone: (outcome: Outcome) => void,
): MenuItem[] {
  const showMtm = useMtm();
  async function autorun(next: boolean) {
    try {
      await strategiesApi.update(strategy.id, { autorun: next });
      onDone({
        text: next
          ? `${strategy.name}: autorun on; it runs every trading day.`
          : `${strategy.name}: autorun off; it stops after this session.`,
      });
    } catch (error) {
      onDone({ text: `${strategy.name}: ${toApiError(error).message}`, failed: true });
    }
  }
  return [
    strategy.running
      ? { label: "Stop strategy…", danger: strategy.open_legs > 0, onSelect: () => onAsk(stopSpec(strategy)) }
      : { label: realAccounts(strategy).length ? "Start live…" : "Start…", onSelect: () => onAsk(startSpec(strategy)) },
    {
      label: strategy.autorun === false ? "Turn autorun on" : "Turn autorun off",
      hidden: strategy.autorun === undefined,
      onSelect: () => void autorun(strategy.autorun === false),
    },
    {
      label: "MTM chart",
      onSelect: () => showMtm({ specs: [{ kind: "strategy", strategyId: strategy.id }] }),
    },
    { label: "Open strategy page", href: `/strategies/${strategy.id}` },
  ];
}

function accountMenuItems(
  strategy: MonitorStrategy,
  account: MonitorStrategyAccount,
  onAsk: (spec: ConfirmSpec) => void,
  onDone: (outcome: Outcome) => void,
): MenuItem[] {
  async function entries(enabled: boolean) {
    try {
      await api(`/strategies/${strategy.id}/accounts/${account.account_id}`, { method: "PATCH", body: { enabled } });
      onDone({
        text: enabled
          ? `${strategy.name}: ${account.label} takes new entries again.`
          : `${strategy.name}: ${account.label} takes no new entries; its open legs keep running.`,
      });
    } catch (error) {
      onDone({ text: `${account.label}: ${toApiError(error).message}`, failed: true });
    }
  }
  return [
    {
      label: account.enabled ? `No new entries on ${account.label}` : `New entries on ${account.label} again`,
      hidden: account.linked === false,
      onSelect: () => void entries(!account.enabled),
    },
    {
      label: `Exit on ${account.label}…`,
      danger: true,
      disabled: account.open_lots <= 0,
      onSelect: () => onAsk(accountExitSpec(strategy, account)),
    },
  ];
}

export function visibleAccounts(strategy: MonitorStrategy): MonitorStrategyAccount[] {
  return strategy.accounts.filter((account) => account.linked !== false || account.open_lots > 0);
}

function AccountChip({
  account,
  strategy,
  showOpen,
}: {
  account: MonitorStrategyAccount;
  strategy: MonitorStrategy;
  showOpen?: boolean;
}) {
  const multiplier = account.multiplier;
  return (
    <span
      className="db-chip"
      data-off={!account.enabled || undefined}
      data-warn={!account.logged_in || account.errors.length > 0 || undefined}
      title={
        [
          !account.logged_in && "Logged out",
          !account.enabled && "No new entries on this account",
          multiplier !== null && multiplierTitle(multiplier),
          account.open_lots ? `${lotsText(account.open_lots)} open` : null,
          ...account.errors,
        ]
          .filter(Boolean)
          .join(" · ") || undefined
      }
    >
      {account.broker && <BrokerMark broker={account.broker} size="sm" />}
      {account.label}
      {multiplier !== null && (
        <MultiplierEdit
          strategyId={strategy.id}
          accountId={account.account_id}
          label={account.label}
          value={multiplier}
          running={strategy.running}
          openLots={account.open_lots}
        />
      )}
      {showOpen && account.open_lots > 0 && <span className="db-chip-open">· {lotsText(account.open_lots)} open</span>}
    </span>
  );
}

function accountOpenLegs(account: MonitorStrategyAccount, legs: LegRow[]): number {
  return account.open_legs ?? legs.filter((leg) => openOn(leg, account.account_id)).length;
}

type Entry = {
  strategy: MonitorStrategy;
  accounts: MonitorStrategyAccount[];
  legs: LegRow[];
  money: MoneyByCurrency;
  openLegs: number;
  kind: MonitorStrategy["kind"];
};

function entryOf(strategy: MonitorStrategy, legs: LegRow[], selected: number | null): Entry | null {
  const mine = legs.filter((leg) => leg.strategy_id === String(strategy.id));
  const all = visibleAccounts(strategy);
  if (selected === null)
    return { strategy, accounts: all, legs: mine, money: strategy.money, openLegs: strategy.open_legs, kind: strategy.kind };
  const account = all.find((item) => item.account_id === selected);
  if (!account) return null;
  return {
    strategy,
    accounts: [account],
    legs: mine,
    money: account.money,
    openLegs: accountOpenLegs(account, mine),
    kind: account.broker === "paper" ? "paper" : "live",
  };
}

type StrategySortKey = "status" | "strategy" | "account" | "legs" | "pnl";

const STRATEGY_COLUMNS: SortColumns<Entry, StrategySortKey> = {
  status: (entry) => rank(entry.strategy),
  strategy: (entry) => entry.strategy.name,
  account: (entry) => entry.accounts.map((account) => account.label).join(", "),
  legs: (entry) => entry.openLegs,
  pnl: (entry) => entry.money.INR?.total ?? Object.values(entry.money)[0]?.total,
};

function ModeTag({ mode, kind }: { mode: MonitorStrategy["mode"]; kind?: MonitorStrategy["kind"] }) {
  return (
    <span className="db-mode" data-mode={mode}>
      {KIND_LABEL[kindOf(kind ?? mode)]}
    </span>
  );
}

function StatusCell({ strategy, kind }: { strategy: MonitorStrategy; kind: MonitorStrategy["kind"] }) {
  const status = strategyStatus(strategy);
  return (
    <span className="db-status" data-tone={status.tone} data-mode={strategy.mode}>
      <ModeTag mode={strategy.mode} kind={kind} />
      <span className="db-dot" />
      {status.label}
    </span>
  );
}

function useEntries(strategy: MonitorStrategy, onDone: (outcome: Outcome) => void) {
  const [busy, setBusy] = useState(false);
  async function toggle() {
    setBusy(true);
    const paused = !strategy.entries_paused;
    try {
      await api(`/strategies/${strategy.id}/entries`, { body: { paused } });
      onDone({
        text: paused
          ? `${strategy.name}: new entries paused. Exits, stops and targets stay active.`
          : `${strategy.name}: new entries resumed.`,
      });
    } catch {
      onDone({ text: `${strategy.name}: couldn't ${paused ? "pause" : "resume"} new entries.`, failed: true });
    } finally {
      setBusy(false);
    }
  }
  return { busy, toggle, label: strategy.entries_paused ? "Resume entries" : "Pause entries" };
}

function WaitingCount({ strategy }: { strategy: MonitorStrategy }) {
  if (!strategy.waiting_legs) return null;
  return (
    <small className="db-waiting-count" title={`${plural(strategy.waiting_legs, "leg")} waiting to enter`}>
      {" "}+{strategy.waiting_legs}
    </small>
  );
}

function Attention({ strategy }: { strategy: MonitorStrategy }) {
  if (strategy.attention === 0) return null;
  return (
    <span className="db-attention" title={`${plural(strategy.attention, "leg")} need attention`}>
      {strategy.attention}!
    </span>
  );
}

function AccountWho({
  account,
  strategy,
  toggle,
}: {
  account: MonitorStrategyAccount;
  strategy: MonitorStrategy;
  toggle?: ReactNode;
}) {
  const multiplier = account.multiplier;
  return (
    <span className="db-sub-who" data-off={!account.enabled || undefined}>
      <span className="db-sub-branch" aria-hidden="true" />
      {toggle}
      {account.broker ? (
        <BrokerMark broker={account.broker} size="sm" />
      ) : (
        <span className="lt-acc-paper" aria-hidden="true">
          P
        </span>
      )}
      <span className="db-sub-name">{account.label}</span>
      {multiplier !== null && (
        <MultiplierEdit
          strategyId={strategy.id}
          accountId={account.account_id}
          label={account.label}
          value={multiplier}
          running={strategy.running}
          openLots={account.open_lots}
        />
      )}
      {!account.logged_in && <span className="db-sub-flag">Logged out</span>}
      {!account.enabled && <span className="db-sub-flag">No new entries</span>}
      {account.errors.length > 0 && (
        <span className="db-sub-flag" title={account.errors.join("\n")}>
          {plural(account.errors.length, "error")}
        </span>
      )}
    </span>
  );
}

const COLUMNS = 7;

function ignoreClick(event: MouseEvent<HTMLElement>): boolean {
  return Boolean((event.target as HTMLElement).closest("a, button, input, label, select, [role='menu']"));
}

function LegsRow({
  strategy,
  accountId,
  nested,
}: {
  strategy: MonitorStrategy;
  accountId?: number;
  nested?: boolean;
}) {
  return (
    <tr className="db-legs-row" data-nested={nested || undefined}>
      <td colSpan={COLUMNS}>
        <StrategyLegs view={strategy} accountId={accountId} />
      </td>
    </tr>
  );
}

function Row({
  entry,
  expanded,
  onToggle,
  onAsk,
  onDone,
  onChanged,
}: {
  entry: Entry;
  expanded: Set<string>;
  onToggle: (key: string) => void;
  onAsk: (spec: ConfirmSpec) => void;
  onDone: (outcome: Outcome) => void;
  onChanged: () => void;
}) {
  const { strategy, accounts, legs } = entry;
  const entries = useEntries(strategy, onDone);
  const menu = useStrategyMenu(strategy, onAsk, onDone);
  const split = accounts.length > 1;
  const key = String(strategy.id);
  const toggleKey = split ? `${key}:folded` : key;
  const open = split ? !expanded.has(toggleKey) : expanded.has(key);
  const what = split ? "accounts" : "legs";
  return (
    <>
      <tr
        className="db-row-openable"
        data-mode={strategy.mode}
        data-open={open || undefined}
        data-split={split || undefined}
        onClick={(event) => {
          if (!ignoreClick(event)) onToggle(toggleKey);
        }}
      >
        <td>
          <StatusCell strategy={strategy} kind={entry.kind} />
        </td>
        <td>
          <span className="db-strategy-name db-strategy-toggle">
            <button
              type="button"
              className="db-split-toggle db-row-toggle"
              aria-expanded={open}
              aria-label={`${open ? "Hide" : "Show"} ${what} of ${strategy.name}`}
              title={open ? `Hide ${what}` : `Show ${what}`}
              onClick={() => onToggle(toggleKey)}
            >
              <ChevronIcon size={14} />
            </button>
            <span className="db-strategy-text">
              <StrategyLink strategyId={strategy.id} title={strategy.state_message ?? strategy.name}>
                {strategy.name}
              </StrategyLink>
              <span className="db-muted">{strategy.symbol}</span>
            </span>
          </span>
        </td>
        <td>
          {split ? (
            <span className="db-muted" title="Each account trades with its own fills; see the rows below">
              {accounts.length} accounts
            </span>
          ) : accounts[0] ? (
            <AccountChip account={accounts[0]} strategy={strategy} />
          ) : (
            <span className="db-muted">No account</span>
          )}
        </td>
        <td>
          {split ? (
            <PositionList legs={legs} accountId={null} onChanged={onChanged} showWaiting />
          ) : (
            accounts[0] && (
              <PositionList legs={legs} accountId={accounts[0].account_id} onChanged={onChanged} showWaiting />
            )
          )}
        </td>
        <td className="db-num">
          {entry.openLegs || <span className="db-muted">0</span>}
          <WaitingCount strategy={strategy} />
          <Attention strategy={strategy} />
        </td>
        <td className="db-num">
          <MoneyList money={entry.money} />
        </td>
        <td className="db-row-actions">
          <button
            type="button"
            className="db-link-button"
            data-tone="danger"
            disabled={strategy.open_legs === 0}
            title={strategy.accounts.length > 1 ? "Exits this strategy's open legs in every account" : undefined}
            onClick={() => onAsk(squareoffSpec(strategy))}
          >
            Square off
          </button>
          <ActionMenu
            label={`More actions for ${strategy.name}`}
            items={[
              ...menu.slice(0, 1),
              {
                label: entries.label,
                hidden: !strategy.running,
                disabled: entries.busy,
                onSelect: () => void entries.toggle(),
              },
              ...menu.slice(1),
              ...(!split && accounts[0] ? accountMenuItems(strategy, accounts[0], onAsk, onDone) : []),
            ]}
          />
        </td>
      </tr>
      {open && !split && <LegsRow strategy={strategy} accountId={accounts[0]?.account_id} />}
      {open &&
        split &&
        accounts.map((account) => {
          const accountKey = `${strategy.id}:${account.account_id}`;
          const accountOpen = expanded.has(accountKey);
          return (
            <Fragment key={account.account_id}>
              <tr
                className="db-sub db-row-openable"
                data-mode={strategy.mode}
                data-open={accountOpen || undefined}
                onClick={(event) => {
                  if (!ignoreClick(event)) onToggle(accountKey);
                }}
              >
                <td className="db-sub-lead" />
                <td colSpan={2}>
                  <AccountWho
                    account={account}
                    strategy={strategy}
                    toggle={
                      <button
                        type="button"
                        className="db-split-toggle db-row-toggle db-sub-row-toggle"
                        aria-expanded={accountOpen}
                        aria-label={`${accountOpen ? "Hide" : "Show"} legs of ${strategy.name} in ${account.label}`}
                        title={accountOpen ? "Hide this account's legs" : "Show this account's legs and fills"}
                        onClick={() => onToggle(accountKey)}
                      >
                        <ChevronIcon size={14} />
                      </button>
                    }
                  />
                </td>
                <td>
                  <PositionList legs={legs} accountId={account.account_id} onChanged={onChanged} />
                </td>
                <td className="db-num">{accountOpenLegs(account, legs) || <span className="db-muted">0</span>}</td>
                <td className="db-num">
                  <MoneyList money={account.money} />
                </td>
                <td className="db-row-actions">
                  <ActionMenu
                    label={`Actions for ${strategy.name} in ${account.label}`}
                    items={accountMenuItems(strategy, account, onAsk, onDone)}
                  />
                </td>
              </tr>
              {accountOpen && <LegsRow strategy={strategy} accountId={account.account_id} nested />}
            </Fragment>
          );
        })}
    </>
  );
}

function CardMenu({
  strategy,
  onAsk,
  onDone,
}: {
  strategy: MonitorStrategy;
  onAsk: (spec: ConfirmSpec) => void;
  onDone: (outcome: Outcome) => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const entries = useEntries(strategy, onDone);

  useEffect(() => {
    if (!open) return;
    function away(event: PointerEvent) {
      const target = event.target as Node;
      if (!box.current?.contains(target) && !menu.current?.contains(target)) setOpen(false);
    }
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", away);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  const canPause = strategy.running;
  const canExit = strategy.open_legs > 0;
  return (
    <div className="db-menu" ref={box}>
      <button
        type="button"
        className="db-menu-button"
        ref={button}
        aria-label={`Actions for ${strategy.name}`}
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={!canPause && !canExit}
        onClick={() => setOpen(!open)}
      >
        ⋯
      </button>
      {open && (
        <Floating anchor={button} panel={menu} placement="below-end">
          {(style) => (
            <div className="db-menu-list" role="menu" ref={menu} style={style}>
              {canPause && (
                <button
                  type="button"
                  role="menuitem"
                  disabled={entries.busy}
                  onClick={() => {
                    setOpen(false);
                    void entries.toggle();
                  }}
                >
                  {entries.label}
                </button>
              )}
              <button
                type="button"
                role="menuitem"
                data-tone="danger"
                disabled={!canExit}
                onClick={() => {
                  setOpen(false);
                  onAsk(squareoffSpec(strategy));
                }}
              >
                Square off{canExit ? ` ${plural(strategy.open_legs, "leg")}` : ""}
              </button>
            </div>
          )}
        </Floating>
      )}
    </div>
  );
}

function Card({
  entry,
  onAsk,
  onDone,
  onChanged,
}: {
  entry: Entry;
  onAsk: (spec: ConfirmSpec) => void;
  onDone: (outcome: Outcome) => void;
  onChanged: () => void;
}) {
  const { strategy, accounts, legs } = entry;
  return (
    <li className="db-card" data-mode={strategy.mode} data-open={entry.openLegs > 0 || undefined}>
      <div className="db-card-head">
        <StrategyLink strategyId={strategy.id} className="db-card-name">
          {strategy.name}
        </StrategyLink>
        <CardMenu strategy={strategy} onAsk={onAsk} onDone={onDone} />
      </div>
      <div className="db-card-meta">
        <StatusCell strategy={strategy} kind={entry.kind} />
        <span className="db-muted">{strategy.symbol}</span>
      </div>
      <ul className="db-card-accounts">
        {accounts.map((account) => (
          <li key={account.account_id}>
            <span className="db-card-account">
              <AccountChip account={account} strategy={strategy} />
              <span className="db-num db-muted">
                {plural(accountOpenLegs(account, legs), "open leg")}
                {accounts.length === 1 && <WaitingCount strategy={strategy} />}
              </span>
              <span className="db-num">
                <MoneyList money={account.money} />
              </span>
            </span>
            <PositionList
              legs={legs}
              accountId={account.account_id}
              onChanged={onChanged}
              empty=""
              showWaiting={accounts.length === 1}
            />
          </li>
        ))}
      </ul>
      {accounts.length > 1 && (
        <PositionList legs={legs} accountId={null} onChanged={onChanged} empty="" showOpen={false} showWaiting />
      )}
      {accounts.length > 1 && (
        <div className="db-card-foot">
          <span>
            <span className="db-muted">Open legs </span>
            <strong className="db-num">{entry.openLegs}</strong>
            <WaitingCount strategy={strategy} />
            <Attention strategy={strategy} />
          </span>
          <span className="db-card-pnl">
            <span className="db-muted">All accounts </span>
            <MoneyList money={entry.money} />
          </span>
        </div>
      )}
    </li>
  );
}

export function Strategies({
  strategies,
  legs,
  selected,
  selectedLabel,
  onAsk,
  onDone,
  onChanged,
}: {
  strategies: MonitorStrategy[];
  legs: LegRow[];
  selected: number | null;
  selectedLabel: string | null;
  onAsk: (spec: ConfirmSpec) => void;
  onDone: (outcome: Outcome) => void;
  onChanged: () => void;
}) {
  const [all, setAll] = useState(false);
  const [expanded, toggle] = useExpanded();
  const table = useSort("dashboard-strategies", STRATEGY_COLUMNS);
  const [view] = usePnlView();
  const active = (strategy: MonitorStrategy) =>
    strategy.running || strategy.open_legs > 0 || strategy.state === "crashed" || strategy.attention > 0;
  const scoped = strategies
    .map((strategy) => entryOf(strategy, legs, selected))
    .filter((entry): entry is Entry => entry !== null);
  const hidden = scoped.filter((entry) => !active(entry.strategy)).length;
  const rows = table.apply(
    scoped
      .filter((entry) => all || active(entry.strategy))
      .sort((a, b) => rank(a.strategy) - rank(b.strategy) || a.strategy.name.localeCompare(b.strategy.name)),
  );
  return (
    <section className="db-section db-strategies" aria-labelledby="db-strategies">
      <div className="db-section-head">
        <h2 id="db-strategies" className="db-section-title">
          Strategies{selectedLabel ? ` in ${selectedLabel}` : ""}
        </h2>
        <span className="db-section-tools">
          {hidden > 0 && (
            <button type="button" className="db-link-button" aria-pressed={all} onClick={() => setAll(!all)}>
              {all ? "Hide stopped" : `Show stopped (${hidden})`}
            </button>
          )}
          <Link href="/positions">Broker positions →</Link>
          <Link href="/strategies">All strategies →</Link>
        </span>
      </div>
      {rows.length === 0 ? (
        <p className="db-quiet">
          {selectedLabel ? `Nothing running in ${selectedLabel}.` : "Nothing running."}{" "}
          <Link href="/strategies">Strategies →</Link>
        </p>
      ) : (
        <>
          <div className="db-table-wrap">
            <table className="db-table">
              <thead>
                <tr>
                  <SortHeader table={table} column="status">
                    Status
                  </SortHeader>
                  <SortHeader table={table} column="strategy">
                    Strategy
                  </SortHeader>
                  <SortHeader table={table} column="account">
                    Account
                  </SortHeader>
                  <th>Open positions · fill</th>
                  <SortHeader table={table} column="legs" className="db-num" end>
                    Open legs
                  </SortHeader>
                  <SortHeader table={table} column="pnl" className="db-num" end>
                    {PNL_VIEW_NAMES[view]}
                  </SortHeader>
                  <th aria-label="Actions" />
                </tr>
              </thead>
              <tbody>
                {rows.map((entry) => (
                  <Row
                    key={entry.strategy.id}
                    entry={entry}
                    expanded={expanded}
                    onToggle={toggle}
                    onAsk={onAsk}
                    onDone={onDone}
                    onChanged={onChanged}
                  />
                ))}
              </tbody>
            </table>
          </div>
          <ul className="db-cards">
            {rows.map((entry) => (
              <Card key={entry.strategy.id} entry={entry} onAsk={onAsk} onDone={onDone} onChanged={onChanged} />
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
