"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api, type Account, type AccountFunds, type LegRow, type MonitorIssue, type MonitorSummary } from "@/lib/api";
import { holdsOn, legForAccount, openOn } from "@/lib/fills";
import { formatTime } from "@/lib/format";
import { useShownMonitor } from "@/lib/monitor";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";

import { Accounts } from "./dashboard-accounts";
import {
  ConfirmDialog,
  ExitPreview,
  exitOutcome,
  plural,
  useNow,
  type ConfirmSpec,
  type ExitReply,
  type Outcome,
} from "./dashboard-kit";
import { Strategies } from "./dashboard-strategies";
import { SystemStrip } from "./dashboard-system";
import { TickerStrip } from "./dashboard-ticker";
import { GitHubStarPrompt } from "./github-star";
import { LegTable } from "./leg-table";
import { KIND_LABEL, kindOf } from "./strategy-badges";
import { activityOf } from "./strategy-status";
import { Notice, Skeleton } from "./ui";

const today = new Intl.DateTimeFormat("en-IN", {
  weekday: "long",
  day: "numeric",
  month: "long",
  timeZone: "Asia/Kolkata",
});

function LiveIndicator({
  streaming,
  updatedAt,
  at,
}: {
  streaming: boolean;
  updatedAt: number | null;
  at: string | null;
}) {
  const now = useNow();
  const fresh = updatedAt !== null && now - updatedAt < 10_000;
  const live = streaming && fresh;
  return (
    <span className="db-live" data-live={live || undefined} role="status">
      <span className="db-dot" />
      {live ? "Live" : updatedAt === null ? "Connecting…" : "Reconnecting…"}
      {at && <span className="db-asof">as of {formatTime(at)} IST</span>}
    </span>
  );
}

function scope(data: MonitorSummary) {
  const running = data.strategies.filter((strategy) => strategy.running);
  const active = running.filter((strategy) => !strategy.entries_paused);
  const paused = running.filter((strategy) => strategy.entries_paused);
  const openLegs = data.strategies.reduce((sum, strategy) => sum + strategy.open_legs, 0);
  const accounts = data.accounts.filter((account) => account.open_legs > 0);
  return { running, active, paused, openLegs, accounts };
}

function split(list: { mode: string }[]): string {
  const live = list.filter((item) => item.mode === "live").length;
  return `${live} live, ${list.length - live} paper`;
}

function pauseSpec(data: MonitorSummary, paused: boolean): ConfirmSpec {
  const { active, paused: held, openLegs } = scope(data);
  const target = [...(paused ? active : held)].sort(
    (a, b) => (a.mode === "live" ? 0 : 1) - (b.mode === "live" ? 0 : 1) || a.name.localeCompare(b.name),
  );
  return {
    title: paused ? "Pause new entries?" : "Resume new entries?",
    lines: [
      <>
        <strong>{plural(target.length, "active strategy", "active strategies")}</strong> ({split(target)})
        {paused ? " stop taking new entries" : " can take new entries again"}:
      </>,
      <span key="list" className="db-dialog-scroll" tabIndex={0} aria-label="Strategies">
        {target.map((strategy) => (
          <span key={strategy.id} className="db-dialog-row">
            <span>{strategy.name}</span>
            <span className="db-muted">{KIND_LABEL[kindOf(strategy.kind ?? strategy.mode)]}</span>
          </span>
        ))}
      </span>,
      <span key="legs" className="db-muted">
        Exits, stops and targets stay active on {plural(openLegs, "open leg")}. Nothing is squared off.
      </span>,
    ],
    confirm: `${paused ? "Pause" : "Resume"} entries on ${plural(target.length, "strategy", "strategies")}`,
    run: async () => {
      const result = await api<{ paused: boolean; changed: number }>("/monitor/entries", { body: { paused } });
      return {
        text: paused
          ? `New entries paused on ${plural(result.changed, "strategy", "strategies")}. ` +
            "Exits, stops and targets stay active."
          : `New entries resumed on ${plural(result.changed, "strategy", "strategies")}.`,
      };
    },
  };
}

function squareoffAllSpec(data: MonitorSummary): ConfirmSpec {
  const { active, openLegs, accounts } = scope(data);
  const live = accounts.filter((account) => account.mode === "live");
  return {
    title: "Square off everything?",
    danger: true,
    lines: [
      <>
        Exit <strong>{plural(openLegs, "open leg")}</strong> on{" "}
        <strong>{accounts.map((account) => account.label).join(", ") || "no account"}</strong> with market orders
        {live.length > 0 ? " (real orders on live accounts, simulated fills on Paper)" : " (simulated fills)"}:
      </>,
      <ExitPreview key="legs" />,
      <>
        New entries get <strong>paused</strong> on {plural(active.length, "active strategy", "active strategies")}{" "}
        ({split(active)}), so nothing enters again until you resume entries. The strategies stay active.
      </>,
    ],
    confirm: openLegs ? `Square off ${plural(openLegs, "leg")} and pause entries` : "Pause all entries",
    run: async () => {
      const body = { confirm: true };
      const result = await api<ExitReply & { paused: number }>("/monitor/squareoff-all", { body });
      const labels = new Map(data.accounts.map((account) => [account.account_id, account.label]));
      const outcome = exitOutcome(result, "Square off everything", labels);
      return {
        ...outcome,
        text: `${outcome.text} New entries paused on ${plural(result.paused, "strategy", "strategies")}.`,
      };
    },
  };
}

function issueAction(issue: MonitorIssue): { href: string; label: string } | null {
  if ((issue.kind === "logged_out" || issue.kind === "logged_out_open") && issue.account_id !== undefined)
    return { href: `/connections/brokers/${issue.account_id}`, label: "Log in" };
  if (issue.kind === "stream" || issue.kind === "no_price") return { href: "/connections/streams", label: "Check feed" };
  if (issue.kind === "unconfirmed_order") return { href: "/orders", label: "Open Orders" };
  if (issue.strategy_id !== undefined) return { href: `/strategies/${issue.strategy_id}`, label: "Open" };
  if (issue.account_id !== undefined) return { href: `/connections/brokers/${issue.account_id}`, label: "Open" };
  return null;
}

function names(list: string[], max = 3): string {
  return list.length > max ? `${list.slice(0, max).join(", ")} +${list.length - max}` : list.join(", ");
}

type Readiness = {
  issues: MonitorIssue[];
  live: { text: string; ready: boolean } | null;
  quiet: { text: string; title: string } | null;
};

function readiness(data: MonitorSummary, accounts: Account[] | undefined): Readiness {
  const brokers = (accounts ?? []).filter((account) => account.broker !== "paper");
  const summaryAccount = new Map(data.accounts.map((account) => [account.account_id, account]));
  const loggedIn = (id: number) =>
    summaryAccount.get(id)?.logged_in ?? brokers.find((account) => account.id === id)?.session.status === "active";

  const liveActive = data.strategies.filter((strategy) => strategy.running && strategy.mode === "live");
  const needed = new Map<number, string>();
  for (const strategy of liveActive)
    for (const account of strategy.accounts)
      if (account.account_id !== 0 && account.linked && account.enabled) needed.set(account.account_id, account.label);

  const holding = data.accounts.filter((account) => account.mode === "live" && account.open_legs > 0);
  const stranded = holding.filter((account) => !account.logged_in);
  const strandedIds = new Set(stranded.map((account) => account.account_id));
  const early: MonitorIssue[] = stranded.map((account) => ({
    severity: "critical",
    kind: "logged_out_open",
    title: `${account.label} is logged out with ${plural(account.open_legs, "open live leg")}`,
    detail: `Exits, stops and targets can't reach the broker until you log in.${
      needed.has(account.account_id) ? " Running strategies can't enter there either." : ""
    }`,
    account_id: account.account_id,
  }));
  const rest = data.issues.filter(
    (issue) => !(issue.kind === "logged_out" && issue.account_id !== undefined && strandedIds.has(issue.account_id)),
  );

  let live: Readiness["live"] = null;
  if (liveActive.length === 0) {
    live = { text: "No live strategy running", ready: true };
  } else {
    const ids = [...needed.keys()];
    const ok = ids.filter(loggedIn).map((id) => needed.get(id) ?? "");
    const out = ids.filter((id) => !loggedIn(id)).map((id) => needed.get(id) ?? "");
    const { running, waiting } = activityOf(liveActive);
    const counted = (count: number) => plural(count, "live strategy", "live strategies");
    const head =
      waiting.length === 0
        ? `${counted(running.length)} running`
        : running.length === 0
          ? `${counted(waiting.length)} waiting`
          : `${counted(running.length)} running, ${waiting.length} waiting`;
    const parts = [head];
    if (ok.length) parts.push(`${names(ok)} logged in`);
    if (out.length) parts.push(`${names(out)} logged out`);
    if (ids.length === 0) parts.push("no broker account enabled");
    live = { text: parts.join(" · "), ready: out.length === 0 && ids.length > 0 };
  }

  let quiet: Readiness["quiet"] = null;
  if (accounts) {
    const holdingIds = new Set(holding.map((account) => account.account_id));
    const idle = brokers.filter(
      (account) => account.session.status !== "active" && !needed.has(account.id) && !holdingIds.has(account.id),
    );
    if (idle.length > 0) {
      const times = idle
        .filter((account) => account.auto_login_enabled && account.auto_login_time)
        .map((account) => account.auto_login_time)
        .sort();
      const parts = [
        `${plural(idle.length, "broker session")} logged out`,
        "not used by active strategies",
      ];
      const [first, last] = [times[0], times[times.length - 1]];
      if (times.length) parts.push(`auto-login ${first}${last !== first ? ` to ${last}` : ""}`);
      quiet = { text: parts.join(" · "), title: idle.map((account) => account.label).join(", ") };
    }
  }

  return { issues: [...early, ...rest], live, quiet };
}

function problemsOf(ready: Readiness): MonitorIssue[] {
  return ready.issues
    .filter((issue) => issue.severity !== "info")
    .sort(
      (a, b) =>
        (a.kind === "logged_out_open" ? 0 : 1) - (b.kind === "logged_out_open" ? 0 : 1) ||
        (a.severity === "critical" ? 0 : 1) - (b.severity === "critical" ? 0 : 1),
    );
}

function ReadyLine({ ready }: { ready: Readiness }) {
  const problems = problemsOf(ready);
  const critical = problems.filter((issue) => issue.severity === "critical").length;
  const info = ready.issues.filter((issue) => issue.severity === "info");
  const paused = info.filter((issue) => issue.kind === "paused");
  return (
    <section className="db-ready" aria-label="Readiness">
      {ready.live && (
        <p className="db-ready-line" data-tone={problems.length === 0 && ready.live.ready ? "ok" : "warn"}>
          <span className="db-dot" />
          {ready.live.text}
          {problems.length > 0 && (
            <a href="#db-problems" className="db-ready-problems" data-critical={critical > 0 || undefined}>
              {plural(problems.length, "problem")} <span aria-hidden="true">↓</span>
            </a>
          )}
        </p>
      )}
      {ready.quiet && (
        <p className="db-ready-quiet" title={ready.quiet.title}>
          {ready.quiet.text}
        </p>
      )}
      {info.length > 0 && (
        <p className="db-info-line">
          {paused.length > 3
            ? `New entries paused on ${plural(paused.length, "strategy", "strategies")}`
            : paused.length > 0
              ? `Entries paused: ${paused.map((issue) => issue.title.replace(/: new entries paused$/, "")).join(", ")}`
              : info.map((issue) => issue.title).join(" · ")}
        </p>
      )}
    </section>
  );
}

function Problems({ ready }: { ready: Readiness }) {
  const problems = problemsOf(ready);
  return (
    <section className="db-section" aria-labelledby="db-problems">
      <div className="db-section-head">
        <h2 id="db-problems" className="db-section-title">
          Problems
        </h2>
      </div>
      {problems.length === 0 ? (
        <p className="db-quiet">None right now.</p>
      ) : (
        <ul className="db-issues">
          {problems.map((issue, index) => {
            const action = issueAction(issue);
            return (
              <li
                key={`${issue.kind}-${issue.strategy_id ?? ""}-${issue.account_id ?? ""}-${index}`}
                data-severity={issue.severity}
              >
                <span className="db-dot" />
                <span className="db-issue-text">
                  <strong>{issue.title}</strong>
                  {issue.detail && (
                    <span className="db-muted" title={issue.detail}>
                      {issue.detail}
                    </span>
                  )}
                </span>
                {action && (
                  <Link href={action.href} className="button button-secondary button-sm">
                    {action.label}
                  </Link>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

function OtherOpenLegs({
  legs,
  strategyIds,
  selected,
  selectedLabel,
  onChanged,
}: {
  legs: LegRow[];
  strategyIds: ReadonlySet<string>;
  selected: number | null;
  selectedLabel: string | null;
  onChanged: () => void;
}) {
  const open = legs.filter(
    (leg) =>
      !strategyIds.has(leg.strategy_id) &&
      (selected === null ? !leg.final : holdsOn(leg, selected) && openOn(leg, selected)),
  );
  const shown = selected === null ? open : open.map((leg) => legForAccount(leg, selected));
  const live = shown.filter((leg) => leg.mode === "live");
  const paper = shown.filter((leg) => leg.mode !== "live");
  if (shown.length === 0) return null;
  return (
    <section className="db-section" aria-labelledby="db-positions">
      <div className="db-section-head">
        <h2 id="db-positions" className="db-section-title">
          Other open legs{selectedLabel ? ` in ${selectedLabel}` : ""}
        </h2>
        <span className="db-section-tools">
          <span className="db-muted">Legs of strategies that are no longer listed</span>
          <Link href="/positions">Broker positions →</Link>
        </span>
      </div>
      <div className="db-legs">
        {live.length > 0 && <LegTable legs={live} showStrategy onChanged={onChanged} label="Open live legs" sortId="open-legs-live" />}
        {paper.length > 0 && (
          <>
            {live.length > 0 && <p className="db-legs-divider">Paper account · simulated</p>}
            <LegTable legs={paper} showStrategy onChanged={onChanged} label="Open paper legs" sortId="open-legs-paper" />
          </>
        )}
      </div>
    </section>
  );
}

function Result({ outcome, onClose }: { outcome: Outcome; onClose: () => void }) {
  const lines = outcome.lines ?? [];
  return (
    <div className="db-toast" data-failed={outcome.failed || undefined} role="status">
      <div className="db-toast-body">
        <p>{outcome.text}</p>
        {lines.length > 0 && (
          <ul className="db-toast-lines">
            {lines.slice(0, 8).map((line, index) => (
              <li key={index} data-failed={line.startsWith("Failed") || undefined}>
                {line}
              </li>
            ))}
            {lines.length > 8 && <li>and {lines.length - 8} more</li>}
          </ul>
        )}
      </div>
      <button type="button" aria-label="Dismiss" onClick={onClose}>
        ×
      </button>
    </div>
  );
}

export function Overview() {
  const { data, streaming, error, updatedAt, refresh } = useShownMonitor();
  const funds = useApi<AccountFunds[]>("/funds");
  const brokerAccounts = useApi<Account[]>("/accounts");
  const [ask, setAsk] = useState<ConfirmSpec | null>(null);
  const [toast, setToast] = useState<Outcome | null>(null);

  usePolling(() => funds.reload(), 60_000);
  usePolling(() => brokerAccounts.reload(), 30_000);

  useEffect(() => {
    if (!toast || toast.failed) return;
    const timer = window.setTimeout(() => setToast(null), toast.lines?.length ? 30_000 : 8000);
    return () => window.clearTimeout(timer);
  }, [toast]);

  const done = useCallback(
    (outcome: Outcome) => {
      setToast(outcome);
      refresh();
    },
    [refresh],
  );
  const close = useCallback(() => setAsk(null), []);

  const counts = data ? scope(data) : null;
  const [selected, setSelected] = useState<number | null>(null);
  const selectedAccount = data?.accounts.find((account) => account.account_id === selected) ?? null;
  const activeSelection = selectedAccount ? selected : null;
  const ready = useMemo(() => (data ? readiness(data, brokerAccounts.data) : null), [data, brokerAccounts.data]);

  return (
    <div className="db">
      <header className="db-head">
        <div>
          <h1>Dashboard</h1>
          <p className="db-date">{today.format(new Date())}</p>
        </div>
        <div className="db-head-tools">
          <LiveIndicator streaming={streaming} updatedAt={updatedAt} at={data?.at ?? null} />
          {data && counts && (
            <>
              {(counts.active.length > 0 || counts.paused.length === 0) && (
                <button
                  type="button"
                  className="button button-secondary button-sm"
                  disabled={counts.active.length === 0}
                  onClick={() => setAsk(pauseSpec(data, true))}
                >
                  {counts.active.length > 0 ? `Pause entries (${counts.active.length} active)` : "Pause entries"}
                </button>
              )}
              {counts.paused.length > 0 && (
                <button
                  type="button"
                  className="button button-secondary button-sm"
                  onClick={() => setAsk(pauseSpec(data, false))}
                >
                  Resume {counts.paused.length} paused
                </button>
              )}
              <button
                type="button"
                className="button button-sm db-danger-outline"
                disabled={counts.openLegs === 0 && counts.active.length === 0}
                onClick={() => setAsk(squareoffAllSpec(data))}
              >
                Square off all…
              </button>
            </>
          )}
        </div>
      </header>

      <TickerStrip />

      {toast && <Result outcome={toast} onClose={() => setToast(null)} />}

      {!data ? (
        error ? (
          <Notice tone="danger" title="Can't load the live book">
            {error}
          </Notice>
        ) : (
          <Skeleton lines={6} />
        )
      ) : (
        <>
          {ready && <ReadyLine ready={ready} />}
          <GitHubStarPrompt />
          <Accounts
            accounts={data.accounts}
            strategies={data.strategies}
            totals={data.totals}
            funds={funds.data}
            selected={activeSelection}
            onSelect={setSelected}
            onAsk={setAsk}
          />
          <Strategies
            strategies={data.strategies}
            legs={data.legs ?? []}
            selected={activeSelection}
            selectedLabel={selectedAccount?.label ?? null}
            onAsk={setAsk}
            onDone={done}
            onChanged={refresh}
          />
          <OtherOpenLegs
            legs={data.legs ?? []}
            strategyIds={new Set(data.strategies.map((strategy) => String(strategy.id)))}
            selected={activeSelection}
            selectedLabel={selectedAccount?.label ?? null}
            onChanged={refresh}
          />
          {ready && <Problems ready={ready} />}
        </>
      )}

      <SystemStrip />

      {ask && <ConfirmDialog spec={ask} onClose={close} onDone={done} />}
    </div>
  );
}
