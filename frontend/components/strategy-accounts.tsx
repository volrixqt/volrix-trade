"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import {
  api,
  toApiError,
  type Account,
  type ExitResult,
  type MonitorStrategy,
  type StrategyControls,
  type StrategyLink,
} from "@/lib/api";
import type { Currency } from "@/lib/format";
import { PNL_VIEW_SHORT, useMonitor, usePnlView } from "@/lib/monitor";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { BrokerMark } from "./broker-mark";
import { SortHeader } from "./sortable";
import { ActionMenu } from "./strategy-menu";
import { lots, Money, plural, sizing } from "./strategy-status";
import { InfoTip } from "./compact-ui";
import { Button, Notice, Skeleton } from "./ui";

const MIN = 1;
const MAX = 100;

function clamp(value: number): number {
  return Math.min(MAX, Math.max(MIN, Math.round(value)));
}

function lotText(value: number): string {
  return `${lots(value)} open lot${value === 1 ? "" : "s"}`;
}

function errorText(error: unknown): string {
  const failure = toApiError(error);
  const fields = Object.values(failure.fields);
  return fields.length > 0 ? fields.join(" ") : failure.message;
}

export function Stepper({
  value,
  onChange,
  label,
  disabled,
}: {
  value: number;
  onChange: (value: number) => void;
  label: string;
  disabled?: boolean;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const shown = draft ?? String(value);

  function settle(text: string) {
    setDraft(null);
    const number = Number(text);
    if (text.trim() !== "" && Number.isFinite(number)) onChange(clamp(number));
  }

  return (
    <span className="strat-stepper">
      <button
        type="button"
        aria-label={`Decrease ${label}`}
        disabled={disabled || value <= MIN}
        onClick={() => onChange(clamp(value - 1))}
      >
        −
      </button>
      <input
        inputMode="numeric"
        aria-label={label}
        value={shown}
        disabled={disabled}
        onChange={(event) => {
          const text = event.target.value.replace(/[^0-9]/g, "");
          setDraft(text);
          if (text !== "" && Number(text) >= MIN && Number(text) <= MAX) onChange(Number(text));
        }}
        onBlur={(event) => draft !== null && settle(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") settle(event.currentTarget.value);
        }}
      />
      <button
        type="button"
        aria-label={`Increase ${label}`}
        disabled={disabled || value >= MAX}
        onClick={() => onChange(clamp(value + 1))}
      >
        +
      </button>
    </span>
  );
}

function SizingStepper({
  label,
  value,
  busy,
  onChange,
}: {
  label: string;
  value: number;
  busy: boolean;
  onChange: (value: number) => void;
}) {
  return (
    <span className="strat-sizing" role="group" aria-label={`Lots per strategy lot on ${label}`}>
      <Stepper label={`${label} lots per strategy lot`} value={value} disabled={busy} onChange={onChange} />
      <span className="strat-sizing-value">× lots</span>
    </span>
  );
}

function SizingChange({
  label,
  current,
  draft,
  running,
  openLots,
  busy,
  onCancel,
  onSave,
}: {
  label: string;
  current: number;
  draft: number;
  running: boolean;
  openLots: number;
  busy: boolean;
  onCancel: () => void;
  onSave: () => void;
}) {
  const when = running ? "from the next entry" : "from the next start";
  const keep = openLots > 0 ? `; the ${lotText(openLots)} open now keep their size` : "";
  return (
    <div className="strat-confirm strat-acc-confirm" role="group" aria-label={`Change size on ${label}`}>
      <div className="strat-confirm-text">
        <p className="strat-confirm-title">
          {label}: {sizing(current)} → {sizing(draft)}
        </p>
        <p>
          {draft} lots on {label} for each strategy lot, {when}
          {keep}.
        </p>
      </div>
      <div className="strat-confirm-buttons">
        <Button size="sm" variant="ghost" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
        <Button size="sm" variant="primary" busy={busy} onClick={onSave}>
          Save
        </Button>
      </div>
    </div>
  );
}

function Toggle({
  checked,
  onChange,
  label,
  disabled,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      className="switch strat-switch"
      disabled={disabled}
      onClick={() => onChange(!checked)}
    >
      <span className="switch-thumb" aria-hidden="true" />
    </button>
  );
}

type Confirm = { kind: "exit" | "remove"; account: StrategyLink } | null;

export function StrategyAccounts({
  strategyId,
  strategyName,
  live,
  onChanged,
}: {
  strategyId: number;
  strategyName: string;
  live: MonitorStrategy | null;
  onChanged: () => void;
}) {
  const base = `/strategies/${strategyId}`;
  const controls = useApi<StrategyControls>(`${base}/accounts`);
  usePolling(controls.reload, 5_000);
  const monitor = useMonitor();
  const [pnlView] = usePnlView();
  const [note, setNote] = useState<string | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<Confirm>(null);
  const [adding, setAdding] = useState(false);
  const [drafts, setDrafts] = useState<Record<number, number>>({});

  function setDraft(accountId: number, value: number | null) {
    setDrafts((current) => {
      const next = { ...current };
      if (value === null) delete next[accountId];
      else next[accountId] = value;
      return next;
    });
  }

  useEffect(() => {
    if (!note) return;
    const timer = window.setTimeout(() => setNote(null), 4500);
    return () => window.clearTimeout(timer);
  }, [note]);

  const data = controls.data;
  const currency: Currency = live?.currency ?? "INR";
  const liveAccounts = new Map((live?.accounts ?? []).map((account) => [account.account_id, account]));
  const columns: SortColumns<StrategyLink> = {
    account: (account) => account.label,
    size: (account) => account.multiplier,
    entries: (account) => (account.enabled ? 0 : 1),
    lots: (account) => (liveAccounts.get(account.account_id)?.open_lots ?? account.open_lots) || null,
    today: (account) => liveAccounts.get(account.account_id)?.money[currency]?.total ?? null,
  };
  const table = useSort("strategy-accounts", columns);

  async function mutate(key: string, request: () => Promise<StrategyControls | null>, fallback?: string) {
    setBusy(key);
    setErrors((current) => ({ ...current, [key]: "" }));
    try {
      const result = await request();
      if (result) {
        controls.setData(result);
        setNote(result.note || fallback || "Saved.");
      } else {
        controls.reload();
      }
      onChanged();
      monitor.refresh();
      return true;
    } catch (error) {
      setErrors((current) => ({ ...current, [key]: errorText(error) }));
      return false;
    } finally {
      setBusy(null);
    }
  }

  function patch(account: StrategyLink, body: { multiplier?: number; enabled?: boolean }) {
    const key = `row-${account.account_id}`;
    return mutate(
      key,
      () => api<StrategyControls>(`${base}/accounts/${account.account_id}`, { method: "PATCH", body }),
      body.multiplier !== undefined
        ? `${account.label}: ${account.multiplier} → ${sizing(body.multiplier)}${running ? " from the next entry" : ""}.`
        : body.enabled
          ? `${account.label} takes new entries again.`
          : `${account.label} takes no new entries.`,
    );
  }

  async function exitAccount(account: StrategyLink) {
    const key = `row-${account.account_id}`;
    setBusy(key);
    setErrors((current) => ({ ...current, [key]: "" }));
    try {
      const result = await api<ExitResult>(`${base}/accounts/${account.account_id}/squareoff`, { method: "POST" });
      setConfirm(null);
      setNote(
        `${account.label}: exit sent for ${result.sent} of ${plural(result.requested, "leg")}.` +
          (result.failed.length ? ` ${result.failed.length} failed: ${result.failed[0].error}` : ""),
      );
      controls.reload();
      monitor.refresh();
    } catch (error) {
      setErrors((current) => ({ ...current, [key]: errorText(error) }));
    } finally {
      setBusy(null);
    }
  }

  async function removeAccount(account: StrategyLink) {
    const ok = await mutate(
      `row-${account.account_id}`,
      () => api<StrategyControls>(`${base}/accounts/${account.account_id}`, { method: "DELETE" }),
      `${account.label} removed.`,
    );
    if (ok) setConfirm(null);
  }

  const running = data?.running ?? false;
  const idle = running && data !== undefined && !data.accounts.some((account) => account.enabled);

  function ask(next: Confirm) {
    if (next) setErrors((current) => ({ ...current, [`row-${next.account.account_id}`]: "" }));
    setConfirm(next);
  }

  return (
    <section className="strat-card strat-accounts" aria-labelledby={`accounts-${strategyId}`}>
      <header className="strat-card-head">
        <div className="strat-card-title">
          <h2 id={`accounts-${strategyId}`}>Accounts</h2>
          <InfoTip label="About accounts and sizing">
            Lots per strategy lot, per account. Changes apply from the next entry; open legs keep their size.
          </InfoTip>
          {idle && <span className="strat-acc-warn">No account takes new entries</span>}
        </div>
        <div className="strat-card-tools">
          {note && (
            <span className="strat-note" role="status">
              {note}
            </span>
          )}
          {data && !adding && (
            <Button size="sm" variant="secondary" onClick={() => setAdding(true)}>
              Add account
            </Button>
          )}
        </div>
      </header>

      {controls.error && !data && <Notice tone="danger">{controls.error.message}</Notice>}
      {!data && !controls.error && <Skeleton lines={2} />}

      {data && (
        <div className="strat-acc-table" role="table" aria-label="Accounts">
          <div className="strat-acc-head" role="row">
            <SortHeader table={table} column="account" as="span">Account</SortHeader>
            <SortHeader table={table} column="size" as="span">Size</SortHeader>
            <SortHeader table={table} column="entries" as="span" title="Accounts taking new entries first">
              New entries
            </SortHeader>
            <SortHeader table={table} column="lots" as="span" end>Open lots</SortHeader>
            <SortHeader table={table} column="today" as="span" end>{PNL_VIEW_SHORT[pnlView]}</SortHeader>
            <span role="columnheader" />
          </div>

          {data.accounts.length === 0 && (
            <p className="strat-acc-empty">No account linked. Add the Paper account to simulate, or a broker account to trade live.</p>
          )}

          {table.apply(data.accounts).map((account) => {
            const key = `row-${account.account_id}`;
            const row = liveAccounts.get(account.account_id);
            const openLots = row?.open_lots ?? account.open_lots;
            const pending = confirm?.account.account_id === account.account_id ? confirm : null;
            const draft = drafts[account.account_id] ?? null;
            return (
              <div
                key={account.account_id}
                className="strat-acc-row"
                role="row"
                data-off={!account.enabled || undefined}
                aria-busy={busy === key || undefined}
              >
                <span className="strat-acc-name" role="cell">
                  <BrokerMark broker={account.broker} size="sm" />
                  <span>
                    <strong>{account.label}</strong>
                    <small data-tone={account.logged_in ? "ok" : "danger"}>
                      {account.broker === "paper" ? "Simulated orders" : account.logged_in ? "Logged in" : "Logged out"}
                      {account.leverage ? ` · ${account.leverage}x leverage` : ""}
                    </small>
                  </span>
                </span>
                <span role="cell">
                  <SizingStepper
                    label={account.label}
                    value={draft ?? account.multiplier}
                    busy={busy === key}
                    onChange={(next) => setDraft(account.account_id, next === account.multiplier ? null : next)}
                  />
                </span>
                <span role="cell" className="strat-acc-switch">
                  <Toggle
                    label={`${account.label} takes new entries`}
                    checked={account.enabled}
                    disabled={busy === key}
                    onChange={(enabled) => void patch(account, { enabled })}
                  />
                  <small>{account.enabled ? "On" : "Off"}</small>
                </span>
                <span role="cell" className="strat-num">
                  {openLots > 0 ? lots(openLots) : <span className="strat-money-none">—</span>}
                </span>
                <span role="cell" className="strat-num">
                  <Money value={row?.money[currency]?.total ?? null} currency={currency} />
                </span>
                <span role="cell" className="strat-acc-menu">
                  <ActionMenu
                    label={`Actions for ${account.label}`}
                    disabled={busy === key}
                    items={[
                      {
                        label: "Exit on this account…",
                        danger: true,
                        disabled: openLots <= 0,
                        onSelect: () => ask({ kind: "exit", account }),
                      },
                      { label: "Remove…", onSelect: () => ask({ kind: "remove", account }) },
                    ]}
                  />
                </span>
                {draft !== null && (
                  <SizingChange
                    label={account.label}
                    current={account.multiplier}
                    draft={draft}
                    running={running}
                    openLots={openLots}
                    busy={busy === key}
                    onCancel={() => setDraft(account.account_id, null)}
                    onSave={async () => {
                      if (await patch(account, { multiplier: draft })) setDraft(account.account_id, null);
                    }}
                  />
                )}
                {pending && (
                  <div className="strat-confirm strat-acc-confirm" data-danger={pending.kind === "exit" || undefined}>
                    <div className="strat-confirm-text">
                      {pending.kind === "exit" ? (
                        <>
                          <p className="strat-confirm-title">Exit on {account.label}</p>
                          <p>
                            Exits {lotText(openLots)} of {strategyName} on {account.label} at market. Other accounts
                            keep their legs; the strategy keeps running.
                          </p>
                        </>
                      ) : (
                        <>
                          <p className="strat-confirm-title">Remove {account.label}</p>
                          <p>
                            It takes no new entries from this strategy.
                            {openLots > 0 && ` Its ${lotText(openLots)} stay managed until they exit.`}
                          </p>
                        </>
                      )}
                    </div>
                    <div className="strat-confirm-buttons">
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={busy === key}
                        onClick={() => {
                          setConfirm(null);
                          setErrors((current) => ({ ...current, [key]: "" }));
                        }}
                      >
                        Cancel
                      </Button>
                      <Button
                        size="sm"
                        variant="danger"
                        busy={busy === key}
                        onClick={() => void (pending.kind === "exit" ? exitAccount(account) : removeAccount(account))}
                      >
                        {pending.kind === "exit" ? "Exit at market" : "Remove"}
                      </Button>
                    </div>
                  </div>
                )}
                {errors[key] && (
                  <p className="strat-flash strat-acc-error" data-tone="danger" role="alert">
                    {errors[key]}
                  </p>
                )}
              </div>
            );
          })}

          {adding && (
            <AddAccount
              linked={new Set(data.accounts.map((account) => account.account_id))}
              delta={data.delta}
              requireLogin={running}
              running={running}
              busy={busy === "add"}
              error={errors.add}
              onCancel={() => {
                setAdding(false);
                setErrors((current) => ({ ...current, add: "" }));
              }}
              onAdd={async (account, multiplier) => {
                const ok = await mutate(
                  "add",
                  () => api<StrategyControls>(`${base}/accounts`, { body: { account_id: account.id, multiplier } }),
                  `${account.label} added at ${sizing(multiplier)}${running ? "; it joins from the next entry" : ""}.`,
                );
                if (ok) setAdding(false);
              }}
            />
          )}
        </div>
      )}
    </section>
  );
}

function AddAccount({
  linked,
  delta,
  requireLogin,
  running,
  busy,
  error,
  onCancel,
  onAdd,
}: {
  linked: Set<number>;
  delta: boolean | undefined;
  requireLogin: boolean;
  running: boolean;
  busy: boolean;
  error?: string;
  onCancel: () => void;
  onAdd: (account: Account, multiplier: number) => void;
}) {
  const accounts = useApi<Account[]>("/accounts");
  const [chosen, setChosen] = useState<number | null>(null);
  const [multiplier, setMultiplier] = useState(1);
  const fits = (account: Account) =>
    delta === undefined || account.broker === "paper" || (account.broker === "delta") === delta;
  const unlinked = (accounts.data ?? []).filter((account) => !linked.has(account.id));
  const options = unlinked.filter(fits);
  const market = delta ? "Delta Exchange" : "Indian";
  const loggedIn = (account: Account) => account.session.status === "active";
  const usable = options.filter((account) => !requireLogin || loggedIn(account));
  const selected = options.find((account) => account.id === chosen) ?? usable[0] ?? null;

  return (
    <div className="strat-acc-add">
      {accounts.error && (
        <p className="strat-flash" data-tone="danger">
          {accounts.error.message}
        </p>
      )}
      {accounts.data && options.length === 0 ? (
        <p className="strat-acc-empty">
          {unlinked.length === 0
            ? "Every account is already linked."
            : `Every ${market} account is already linked; ${delta ? "this strategy trades only on Delta Exchange or the Paper account" : "Delta Exchange accounts trade only BTC and ETH strategies"}.`}{" "}
          <Link href="/connections/brokers/new">Connect another broker</Link>
        </p>
      ) : (
        <div className="strat-acc-add-row">
          <label className="strat-select">
            <span>Account</span>
            <select
              value={selected?.id ?? ""}
              onChange={(event) => setChosen(Number(event.target.value))}
              disabled={!accounts.data}
            >
              {options.map((account) => (
                <option key={account.id} value={account.id} disabled={requireLogin && !loggedIn(account)}>
                  {account.label} · {account.broker_name}
                  {loggedIn(account) ? "" : " · logged out"}
                </option>
              ))}
            </select>
          </label>
          <span className="strat-select">
            <span>Lots per strategy lot</span>
            <Stepper label="New account lots per strategy lot" value={multiplier} onChange={setMultiplier} />
          </span>
          <span className="strat-acc-add-buttons">
            <Button size="sm" variant="ghost" onClick={onCancel} disabled={busy}>
              Cancel
            </Button>
            <Button
              size="sm"
              variant="primary"
              busy={busy}
              disabled={!selected || (requireLogin && !loggedIn(selected))}
              onClick={() => selected && onAdd(selected, multiplier)}
            >
              Add
            </Button>
          </span>
        </div>
      )}
      {selected && (
        <p className="strat-acc-add-state">
          <span data-tone={loggedIn(selected) ? "ok" : "danger"}>
            {selected.label} is {loggedIn(selected) ? "logged in" : "logged out"}
          </span>
          {loggedIn(selected)
            ? running
              ? `. It joins from the next entry at ${sizing(multiplier)}; legs already open stay on their accounts.`
              : `. It trades at ${sizing(multiplier)} from the next start.`
            : running
              ? ". Log in before adding it while the strategy runs live."
              : ". Log in before you start the strategy, or its orders there fail."}
          {!loggedIn(selected) && (
            <>
              {" "}
              <Link href="/connections/brokers">Log in</Link>
            </>
          )}
        </p>
      )}
      {requireLogin && options.some((account) => !loggedIn(account)) && (
        <p className="strat-acc-hint">Logged-out accounts can&apos;t join while it runs live.</p>
      )}
      {error && (
        <p className="strat-flash" data-tone="danger" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
