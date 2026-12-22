"use client";

import { useEffect, useState } from "react";

import { api, toApiError } from "@/lib/api";
import { useMonitor } from "@/lib/monitor";

import { ConnDialog } from "./conn-dialog";
import { activeOn, activeText, activityOf } from "./strategy-status";
import { Button, Notice } from "./ui";

type Action = "stop" | "stop_squareoff";

type KillAccount = {
  account_id: number;
  label: string;
  broker: string;
  mode: "live" | "paper";
  logged_in: boolean;
  disabled: boolean;
  running_strategies: number;
  open_legs: number;
  selected: boolean;
};

type KillPlan = {
  action: Action;
  every_account: boolean;
  confirmed: boolean;
  accounts: KillAccount[];
  stop: { strategy_id: number; name: string; account_ids: number[]; square_off: boolean }[];
  disable: { strategy_id: number; name: string; account_ids: number[]; keeps: string[] }[];
  exits: {
    uid: string;
    symbol: string;
    strategy: string;
    account_id: number;
    account: string;
    lots: number;
    by_strategy: boolean;
  }[];
  legs_kept: number;
  result: {
    stopped: number;
    disabled: number;
    exits_requested: number;
    exits_sent: number;
    failures: { what: string; message: string }[];
  } | null;
};

const ACTIONS: { action: Action; label: string; hint: string }[] = [
  {
    action: "stop_squareoff",
    label: "Stop and square off",
    hint: "Stop the strategies and exit every open leg on these accounts with market orders.",
  },
  {
    action: "stop",
    label: "Stop only",
    hint: "Stop the strategies. Open legs stay open, still protected by their stops and targets.",
  },
];

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

function lots(value: number): string {
  return `${Number.isInteger(value) ? value : value.toFixed(4).replace(/0+$/, "")} ${value === 1 ? "lot" : "lots"}`;
}

function PowerIcon() {
  return (
    <svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true">
      <path d="M8 1.75v5.5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
      <path
        d="M4.6 3.9a5.25 5.25 0 1 0 6.8 0"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function KillSwitchButton() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className="ks-trigger"
        onClick={() => setOpen(true)}
        title="Kill switch: stop trading on every account or chosen ones"
        aria-haspopup="dialog"
      >
        <PowerIcon />
        <span className="ks-trigger-label">Kill switch</span>
      </button>
      {open && <KillSwitchDialog onClose={() => setOpen(false)} />}
    </>
  );
}

export function KillSwitchDialog({ onClose, initial }: { onClose: () => void; initial?: number[] }) {
  const { data: monitor } = useMonitor();
  const [step, setStep] = useState<"choose" | "review" | "done">("choose");
  const [action, setAction] = useState<Action>("stop_squareoff");
  const [accounts, setAccounts] = useState<KillAccount[] | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [plan, setPlan] = useState<KillPlan | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    api<KillPlan>("/monitor/kill-switch", { body: { action: "stop_squareoff", account_ids: [] } }).then(
      (reply) => {
        if (!active) return;
        setAccounts(reply.accounts);
        const known = reply.accounts.map((account) => account.account_id);
        const wanted = initial?.filter((id) => known.includes(id)) ?? [];
        setSelected(new Set(wanted.length ? wanted : known));
      },
      (reason: unknown) => active && setError(toApiError(reason, "Couldn't load the accounts.").message),
    );
    return () => {
      active = false;
    };
  }, [initial]);

  const all = accounts !== null && accounts.length > 0 && selected.size === accounts.length;
  const ids = all ? [] : [...selected];

  function close() {
    if (!busy) onClose();
  }

  function toggle(id: number) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function send(confirm: boolean) {
    setBusy(true);
    setError(null);
    try {
      const reply = await api<KillPlan>("/monitor/kill-switch", { body: { action, account_ids: ids, confirm } });
      setPlan(reply);
      setStep(confirm ? "done" : "review");
    } catch (reason) {
      setError(toApiError(reason, confirm ? "The kill switch didn't go through." : "Couldn't build the plan.").message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <ConnDialog label="Kill switch" onClose={close} size="md">
      <div className="ks">
        <header className="ks-head">
          <span className="ks-head-icon">
            <PowerIcon />
          </span>
          <div>
            <h2>Kill switch</h2>
            <p className="muted">
              {step === "choose" && "Stop trading on every account or the ones you choose. Nothing happens until you confirm."}
              {step === "review" && "Check what will happen, then confirm."}
              {step === "done" && "Sent. The updates feed has the record."}
            </p>
          </div>
        </header>

        {error && <Notice tone="danger">{error}</Notice>}

        {step === "choose" && (
          <>
            <fieldset className="ks-actions">
              <legend>What to do</legend>
              {ACTIONS.map((item) => (
                <label key={item.action} className="ks-action" data-checked={action === item.action || undefined}>
                  <input
                    type="radio"
                    name="ks-action"
                    value={item.action}
                    checked={action === item.action}
                    onChange={() => setAction(item.action)}
                  />
                  <span>
                    <strong>{item.label}</strong>
                    <small>{item.hint}</small>
                  </span>
                </label>
              ))}
            </fieldset>

            <fieldset className="ks-accounts">
              <legend>
                <label className="ks-all">
                  <input
                    type="checkbox"
                    checked={all}
                    disabled={!accounts?.length}
                    ref={(node) => {
                      if (node) node.indeterminate = selected.size > 0 && !all;
                    }}
                    onChange={() =>
                      setSelected(all || !accounts ? new Set() : new Set(accounts.map((account) => account.account_id)))
                    }
                  />
                  <span>All accounts</span>
                </label>
                {accounts && (
                  <span className="muted">
                    {selected.size} of {accounts.length} chosen
                  </span>
                )}
              </legend>
              {accounts === null && !error && <p className="muted ks-loading">Loading accounts…</p>}
              {accounts?.length === 0 && <p className="muted">No broker accounts.</p>}
              <ul>
                {accounts?.map((account) => (
                  <li key={account.account_id}>
                    <label className="ks-account" data-checked={selected.has(account.account_id) || undefined}>
                      <input
                        type="checkbox"
                        checked={selected.has(account.account_id)}
                        onChange={() => toggle(account.account_id)}
                      />
                      <span className="ks-account-name">
                        <strong>{account.label}</strong>
                        <span className="ks-tag" data-mode={account.mode}>
                          {account.mode === "paper" ? "Paper" : "Live"}
                        </span>
                        {!account.logged_in && <span className="ks-flag">logged out</span>}
                        {account.disabled && <span className="ks-flag">disabled</span>}
                      </span>
                      <span className="ks-account-counts muted">
                        {activeText(
                          account.running_strategies,
                          activityOf(activeOn(account.account_id, monitor?.strategies ?? [])),
                        )}{" "}
                        ·{" "}
                        {plural(account.open_legs, "open leg")}
                      </span>
                    </label>
                  </li>
                ))}
              </ul>
            </fieldset>

            <div className="ks-footer">
              <Button variant="ghost" size="sm" onClick={close}>
                Cancel
              </Button>
              <Button
                variant="danger"
                size="sm"
                busy={busy}
                busyLabel="Checking…"
                disabled={selected.size === 0}
                onClick={() => send(false)}
              >
                Review…
              </Button>
            </div>
          </>
        )}

        {step === "review" && plan && <Review plan={plan} />}
        {step === "review" && plan && (
          <div className="ks-footer">
            <Button variant="ghost" size="sm" onClick={() => setStep("choose")} disabled={busy}>
              Back
            </Button>
            <Button
              variant="danger"
              size="sm"
              busy={busy}
              busyLabel="Sending…"
              disabled={nothing(plan)}
              onClick={() => send(true)}
            >
              {confirmLabel(plan)}
            </Button>
          </div>
        )}

        {step === "done" && plan?.result && <Done plan={plan} />}
        {step === "done" && (
          <div className="ks-footer">
            <Button variant="secondary" size="sm" onClick={close}>
              Close
            </Button>
          </div>
        )}
      </div>
    </ConnDialog>
  );
}

function nothing(plan: KillPlan): boolean {
  return plan.stop.length === 0 && plan.disable.length === 0 && plan.exits.length === 0;
}

function confirmLabel(plan: KillPlan): string {
  const parts: string[] = [];
  if (plan.stop.length) parts.push(`stop ${plural(plan.stop.length, "strategy", "strategies")}`);
  if (plan.disable.length && !plan.stop.length) parts.push("turn off entries");
  if (plan.exits.length) parts.push(`exit ${plural(plan.exits.length, "leg")}`);
  if (!parts.length) return "Nothing to do";
  const text = parts.join(" and ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function Review({ plan }: { plan: KillPlan }) {
  const chosen = plan.accounts.filter((account) => account.selected);
  const live = chosen.filter((account) => account.mode === "live");
  const labels = new Map(plan.accounts.map((account) => [account.account_id, account.label]));
  return (
    <div className="ks-review">
      <p className="ks-scope">
        <strong>{plan.action === "stop_squareoff" ? "Stop and square off" : "Stop only"}</strong> on{" "}
        {plan.every_account ? <strong>every account</strong> : <strong>{chosen.map((a) => a.label).join(", ")}</strong>}
      </p>
      {nothing(plan) && (
        <Notice tone="info">
          Nothing is running or open on {plan.every_account ? "any account" : "these accounts"}, so there is
          nothing to stop.
        </Notice>
      )}

      {plan.stop.length > 0 && (
        <section>
          <h3>Strategies stopped ({plan.stop.length})</h3>
          <ul>
            {plan.stop.map((item) => (
              <li key={item.strategy_id}>
                <strong>{item.name}</strong>
                <span className="muted">
                  {" "}
                  · {item.account_ids.map((id) => labels.get(id) ?? `Account ${id}`).join(", ") || "no account"}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {plan.disable.length > 0 && (
        <section>
          <h3>No new entries on the chosen accounts ({plan.disable.length})</h3>
          <p className="muted">These strategies also trade elsewhere, so they keep running there.</p>
          <ul>
            {plan.disable.map((item) => (
              <li key={item.strategy_id}>
                <strong>{item.name}</strong>
                <span className="muted"> · keeps trading on {item.keeps.join(", ")}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {plan.action === "stop_squareoff" && plan.exits.length > 0 && (
        <section>
          <h3>Legs exited at market ({plan.exits.length})</h3>
          <ul className="ks-legs">
            {plan.exits.map((leg) => (
              <li key={`${leg.uid}:${leg.account_id}`}>
                <strong>{leg.symbol}</strong>
                <span className="muted">
                  {" "}
                  · {leg.account} · {lots(leg.lots)} · {leg.strategy}
                </span>
              </li>
            ))}
          </ul>
          {live.length > 0 && (
            <p className="ks-warn">Real market orders on {live.map((account) => account.label).join(", ")}.</p>
          )}
        </section>
      )}

      {plan.action === "stop" && plan.legs_kept > 0 && (
        <p className="muted">
          {plural(plan.legs_kept, "open leg")} stay open on these accounts, protected by their stops and targets.
        </p>
      )}
    </div>
  );
}

function Done({ plan }: { plan: KillPlan }) {
  const result = plan.result;
  if (!result) return null;
  return (
    <div className="ks-review">
      <ul className="ks-done">
        <li>
          Stopped <strong>{result.stopped}</strong> of {plural(plan.stop.length, "strategy", "strategies")}.
        </li>
        {result.disabled > 0 && (
          <li>
            New entries turned off for {plural(result.disabled, "strategy account", "strategy accounts")}; they
            keep trading on their other accounts.
          </li>
        )}
        {plan.action === "stop_squareoff" && (
          <li>
            Sent <strong>{result.exits_sent}</strong> of {plural(result.exits_requested, "exit")}. The legs close as
            the orders fill.
          </li>
        )}
      </ul>
      {result.failures.length > 0 && (
        <Notice tone="danger" title="Not everything went through">
          <ul>
            {result.failures.map((failure, index) => (
              <li key={index}>
                {failure.what}: {failure.message}
              </li>
            ))}
          </ul>
        </Notice>
      )}
    </div>
  );
}
