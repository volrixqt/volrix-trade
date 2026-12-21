"use client";

import { useState } from "react";

import type { PerformanceScopes } from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { BrokeragePanel } from "./performance-brokerage";
import { PerformanceReport } from "./performance-report";
import { Notice, PageHeader, Skeleton } from "./ui";

function parseId(value: string): number | null {
  const id = Number(value);
  return value && Number.isInteger(id) && id > 0 ? id : null;
}

export function PerformancePage() {
  const scopes = useApi<PerformanceScopes>("/performance/scopes");
  const [strategyId, setStrategyId] = useState<number | null>(null);
  const [accountId, setAccountId] = useState<number | null>(null);
  const [priced, setPriced] = useState(0);
  const data = scopes.data;
  const strategy = data?.strategies.find((item) => item.id === strategyId) ?? null;
  const accounts = data ? (strategy ? data.accounts.filter((item) => strategy.accounts.includes(item.id)) : data.accounts) : [];
  const strategies = data
    ? accountId
      ? data.strategies.filter((item) => item.accounts.includes(accountId))
      : data.strategies
    : [];

  return (
    <>
      <PageHeader
        title="Performance"
        description="Closed trades from every strategy and account, with charges, drawdowns and a check against the broker."
      />
      <div className="pf-scope">
        <label className="pf-scope-field">
          <span>Strategy</span>
          <select
            value={strategyId ?? ""}
            disabled={!data}
            onChange={(event) => setStrategyId(parseId(event.target.value))}
          >
            <option value="">All strategies</option>
            {strategies.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name} ({item.trades})
              </option>
            ))}
          </select>
        </label>
        <label className="pf-scope-field">
          <span>Account</span>
          <select value={accountId ?? ""} disabled={!data} onChange={(event) => setAccountId(parseId(event.target.value))}>
            <option value="">All accounts</option>
            {accounts.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label} ({item.trades})
              </option>
            ))}
          </select>
        </label>
      </div>
      {scopes.error && !data && <Notice tone="danger">{scopes.error.message}</Notice>}
      {!data && !scopes.error ? (
        <Skeleton lines={8} />
      ) : (
        <PerformanceReport
          key={`${strategyId ?? "all"}-${accountId ?? "all"}-${priced}`}
          strategyId={strategyId}
          accountId={accountId}
          pending={data?.pending}
          onBuilt={scopes.reload}
          onPick={(pick) => {
            if (pick.accountId !== undefined) setAccountId(pick.accountId);
            if (pick.strategyId !== undefined) setStrategyId(pick.strategyId);
          }}
        />
      )}
      <BrokeragePanel onChanged={() => setPriced((value) => value + 1)} />
    </>
  );
}

export function StrategyPerformance({ strategyId }: { strategyId: number }) {
  const scopes = useApi<PerformanceScopes>("/performance/scopes");
  const [accountId, setAccountId] = useState<number | null>(null);
  const strategy = scopes.data?.strategies.find((item) => item.id === strategyId);
  const accounts = scopes.data && strategy ? scopes.data.accounts.filter((item) => strategy.accounts.includes(item.id)) : [];

  return (
    <div className="pf-tab">
      {accounts.length > 0 && (
        <div className="pf-scope">
          <label className="pf-scope-field">
            <span>Account</span>
            <select value={accountId ?? ""} onChange={(event) => setAccountId(parseId(event.target.value))}>
              <option value="">All accounts</option>
              {accounts.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}
      <PerformanceReport
        key={accountId ?? "all"}
        strategyId={strategyId}
        accountId={accountId}
        pending={scopes.data?.pending}
        onBuilt={scopes.reload}
        onPick={(pick) => {
          if (pick.accountId !== undefined) setAccountId(pick.accountId);
        }}
      />
    </div>
  );
}
