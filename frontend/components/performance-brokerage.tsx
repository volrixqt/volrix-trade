"use client";

import { useState, type FormEvent } from "react";

import { ApiError, performanceApi, type BrokerageMethod, type PerformanceBrokerage } from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { ConnDialog } from "./conn-dialog";
import { Button, Notice, Skeleton } from "./ui";

const METHODS: { value: BrokerageMethod; label: string }[] = [
  { value: "order", label: "Flat per order" },
  { value: "lot", label: "Per lot, each side" },
  { value: "percent", label: "Percent, capped per order" },
];

function describe(plan: PerformanceBrokerage, sign: string): string {
  if (plan.method === "lot") return `${sign}${plan.rate} per lot on each side`;
  if (plan.method === "percent") return `${plan.percent}% of order value, at most ${sign}${plan.rate} an order`;
  return plan.rate === 0 ? "No brokerage" : `${sign}${plan.rate} per executed order`;
}

function PlanRow({ plan, onSaved }: { plan: PerformanceBrokerage; onSaved: (plan: PerformanceBrokerage) => void }) {
  const [method, setMethod] = useState<BrokerageMethod>(plan.method);
  const [rate, setRate] = useState(String(plan.rate));
  const [percent, setPercent] = useState(String(plan.percent));
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [saved, setSaved] = useState<number | null>(null);
  const sign = plan.broker === "delta" ? "$" : "₹";
  const rateValue = Number(rate);
  const percentValue = Number(percent);
  const invalid =
    rate.trim() === "" ||
    !Number.isFinite(rateValue) ||
    rateValue < 0 ||
    (method === "percent" && (percent.trim() === "" || !Number.isFinite(percentValue) || percentValue < 0));
  const changed = method !== plan.method || rateValue !== plan.rate || (method === "percent" && percentValue !== plan.percent);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (invalid) return;
    setBusy(true);
    setProblem(null);
    setSaved(null);
    try {
      const next = await performanceApi.saveBrokerage(plan.account_id, {
        method,
        rate: rateValue,
        percent: method === "percent" ? percentValue : plan.percent,
      });
      onSaved({ ...plan, ...next });
      setSaved(next.repriced);
    } catch (error) {
      setProblem(error instanceof ApiError ? error.message : "Couldn't save the brokerage plan.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="pf-plan" onSubmit={submit}>
      <div className="pf-plan-name">
        <strong>{plan.label}</strong>
        <span className="pf-faint">{describe(plan, sign)}</span>
      </div>
      <label className="pf-plan-field">
        <span>Method</span>
        <select value={method} onChange={(event) => setMethod(event.target.value as BrokerageMethod)}>
          {METHODS.map((item) => (
            <option key={item.value} value={item.value}>
              {item.label}
            </option>
          ))}
        </select>
      </label>
      <label className="pf-plan-field">
        <span>{method === "percent" ? `Cap (${sign})` : `Rate (${sign})`}</span>
        <input inputMode="decimal" value={rate} onChange={(event) => setRate(event.target.value)} aria-invalid={invalid || undefined} />
      </label>
      {method === "percent" && (
        <label className="pf-plan-field">
          <span>Percent</span>
          <input inputMode="decimal" value={percent} onChange={(event) => setPercent(event.target.value)} />
        </label>
      )}
      <div className="pf-plan-actions">
        <Button type="submit" size="sm" busy={busy} disabled={invalid || !changed}>
          Save
        </Button>
        {saved !== null && !changed && (
          <span className="pf-faint">{saved === 1 ? "Saved · 1 trade re-priced" : `Saved · ${saved} trades re-priced`}</span>
        )}
        {problem && <span className="field-error">{problem}</span>}
      </div>
    </form>
  );
}

const BROKERAGE_NOTE =
  "Saving a plan re-prices that account's trades right away, so net P&L and every metric follow it. Delta Exchange has no brokerage; its trading fees are counted separately.";

function BrokeragePlans({ load, onChanged }: { load: boolean; onChanged?: () => void }) {
  const plans = useApi<PerformanceBrokerage[]>(load ? "/performance/brokerage" : null);

  function replace(next: PerformanceBrokerage) {
    if (!plans.data) return;
    plans.setData(plans.data.map((plan) => (plan.account_id === next.account_id ? next : plan)));
    onChanged?.();
  }

  return (
    <>
      {plans.error && !plans.data && <Notice tone="danger">{plans.error.message}</Notice>}
      {load && !plans.data && !plans.error && <Skeleton lines={3} />}
      {plans.data && plans.data.length === 0 && <p className="pf-quiet">No broker accounts yet.</p>}
      {plans.data && plans.data.map((plan) => <PlanRow key={plan.account_id} plan={plan} onSaved={replace} />)}
    </>
  );
}

export function BrokeragePanel({ onChanged }: { onChanged?: () => void }) {
  const [open, setOpen] = useState(false);

  return (
    <details className="pf-card pf-brokerage" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>
        <span className="pf-brokerage-title">Brokerage</span>
        <span className="pf-faint">Each account&apos;s brokerage plan, used for net P&amp;L</span>
      </summary>
      <p className="pf-note">{BROKERAGE_NOTE}</p>
      <BrokeragePlans load={open} onChanged={onChanged} />
    </details>
  );
}

export function BrokerageButton({ onChanged }: { onChanged: () => void }) {
  const [open, setOpen] = useState(false);

  return (
    <>
      <Button type="button" size="sm" variant="ghost" onClick={() => setOpen(true)}>
        Change brokerage
      </Button>
      {open && (
        <ConnDialog label="Brokerage" onClose={() => setOpen(false)} size="lg">
          <div className="pf-un">
            <header className="pf-un-intro">
              <h2>Brokerage per account</h2>
              <p className="pf-faint">{BROKERAGE_NOTE}</p>
            </header>
            <BrokeragePlans load onChanged={onChanged} />
          </div>
        </ConnDialog>
      )}
    </>
  );
}
