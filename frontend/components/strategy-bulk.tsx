"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";

import { api, strategiesApi, toApiError, type StrategyControls as ControlsState } from "@/lib/api";
import { useMonitor } from "@/lib/monitor";

import { heldOn, LegLines, StartAccounts, strategyActions, useOpenLegs } from "./strategy-controls";
import { PAPER_BROKER, plural, sizing, StatusText, statusOf, type StrategyView } from "./strategy-status";
import { Button } from "./ui";

type Action = "start" | "stop" | "stopexit" | "pause" | "resume";
type Outcome = { state: "waiting" | "running" | "done" | "failed"; message?: string };
type Step = { view: StrategyView; skip: string | null };

const CONCURRENCY = 2;

function strategies(count: number): string {
  return `${count} ${count === 1 ? "strategy" : "strategies"}`;
}

const ACTIONS: { action: Action; label: string; danger?: boolean }[] = [
  { action: "start", label: "Start…" },
  { action: "stop", label: "Stop…" },
  { action: "stopexit", label: "Stop and square off…", danger: true },
  { action: "pause", label: "Pause entries" },
  { action: "resume", label: "Resume entries" },
];

const TITLE: Record<Action, (count: number) => string> = {
  start: (count) => `Start ${strategies(count)}`,
  stop: (count) => `Stop ${strategies(count)}`,
  stopexit: (count) => `Stop and square off ${strategies(count)}`,
  pause: (count) => `Pause entries on ${strategies(count)}`,
  resume: (count) => `Resume entries on ${strategies(count)}`,
};

const DONE: Record<Action, (count: number) => string> = {
  start: (count) => `Started ${strategies(count)}.`,
  stop: (count) => `Stop sent for ${strategies(count)}.`,
  stopexit: (count) => `Stop and square off sent for ${strategies(count)}.`,
  pause: (count) => `Entries paused on ${strategies(count)}.`,
  resume: (count) => `Entries resumed on ${strategies(count)}.`,
};

function skipReason(action: Action, view: StrategyView): string | null {
  const actions = strategyActions(view);
  const legs = view.open + view.waiting;
  const stopping = view.state === "stopping";
  switch (action) {
    case "start":
      return actions.canStart ? null : `Already started (${statusOf(view).state.toLowerCase()})`;
    case "stop":
      return actions.canStop ? null : stopping ? "Already stopping" : "Already stopped";
    case "stopexit":
      if (actions.canStop || legs > 0) return null;
      return stopping ? "Already stopping, with no open legs" : "Already stopped, with no open legs";
    case "pause":
      if (!actions.canPause) return "Not running";
      return view.entriesPaused ? "Entries already paused" : null;
    case "resume":
      if (!actions.canPause) return "Not running";
      return view.entriesPaused ? null : "Entries aren't paused";
  }
}

function isLive(view: StrategyView): boolean {
  return view.mode === "live";
}

function moneyAction(action: Action, view: StrategyView): boolean {
  if (!isLive(view)) return false;
  if (action === "start" || action === "resume") return true;
  return action === "stopexit" && view.open > 0;
}

async function perform(action: Action, view: StrategyView): Promise<string | null> {
  if (action === "start") await strategiesApi.start(view.id, false);
  else if (action === "stop") await strategiesApi.stop(view.id, false);
  else if (action === "stopexit") await strategiesApi.stop(view.id, true);
  else {
    const result = await api<ControlsState>(`/strategies/${view.id}/entries`, { body: { paused: action === "pause" } });
    return result.note || null;
  }
  return null;
}

export function SelectAll({
  shown,
  selected,
  onChange,
  children,
  className,
}: {
  shown: number;
  selected: number;
  onChange: (all: boolean) => void;
  children?: ReactNode;
  className?: string;
}) {
  const all = shown > 0 && selected === shown;
  return (
    <label className={className ?? "bulk-all"}>
      <input
        type="checkbox"
        className="bulk-check"
        checked={all}
        disabled={shown === 0}
        ref={(element) => {
          if (element) element.indeterminate = selected > 0 && !all;
        }}
        aria-label={all ? `Clear selection of the ${strategies(shown)} shown` : `Select all ${strategies(shown)} shown`}
        onChange={() => onChange(!all)}
      />
      {children}
    </label>
  );
}

function Legs({ view }: { view: StrategyView }) {
  const legs = useOpenLegs(view.id, view.open + view.waiting > 0);
  return <LegLines legs={legs} />;
}

function Detail({ action, view }: { action: Action; view: StrategyView }) {
  const live = isLive(view);
  const legs = view.open + view.waiting;
  const enabled = view.accounts.filter((account) => account.enabled);
  const loggedOut = enabled.filter((account) => !account.loggedIn);
  const paper = enabled.filter((account) => account.broker === PAPER_BROKER);
  if (action === "start") {
    return (
      <>
        {live ? (
          <>
            <p className="strat-confirm-money">Starts trading real money on these accounts:</p>
            <StartAccounts view={view} />
            {loggedOut.length > 0 && (
              <p className="strat-confirm-warn">
                {loggedOut.map((account) => account.label).join(", ")} {loggedOut.length === 1 ? "is" : "are"} logged
                out: orders there fail until you log in.
              </p>
            )}
          </>
        ) : paper.length > 0 ? (
          <p>
            Simulated orders on {paper.map((account) => `${account.label} · ${sizing(account.multiplier)}`).join(", ")};
            no real money.
          </p>
        ) : (
          <p className="strat-confirm-warn">No account takes new entries, so it can&apos;t start.</p>
        )}
        {legs > 0 && <p>Continues managing its {plural(legs, "open leg")}.</p>}
      </>
    );
  }
  if (action === "stop") {
    if (legs === 0) return <p>Stops. It has no open legs, so nothing stays open.</p>;
    return (
      <p>
        Stops.{" "}
        <strong className="strat-confirm-key">
          {plural(legs, "leg")} {legs === 1 ? "stays" : "stay"} open
        </strong>{" "}
        on {heldOn(view)}; {legs === 1 ? "its" : "their"}
        stop-loss, target and trailing rules keep running in the leg handler.
      </p>
    );
  }
  if (action === "stopexit") {
    const active = strategyActions(view).canStop;
    const parts = [
      active ? "Stops" : "Already stopped",
      view.waiting > 0
        ? `cancels ${plural(view.waiting, "waiting leg")} and their pending entry orders`
        : "cancels any pending entry order",
      view.open > 0 ? `exits ${plural(view.open, "open leg")} at market on ${heldOn(view)}` : "no open legs to exit",
    ];
    return (
      <>
        <p>{parts.join(", ")}.</p>
        {live && view.open > 0 && (
          <p className="strat-confirm-money">
            Live money: exit orders go to the broker at market{paper.length > 0 ? " (simulated on Paper)." : "."}
          </p>
        )}
        {legs > 0 && <Legs view={view} />}
      </>
    );
  }
  if (action === "pause") return <p>Takes no new entries. Stop-loss, targets and exits continue.</p>;
  return (
    <p className={live ? "strat-confirm-money" : undefined}>
      Takes new entries again{live ? " with real money." : "."}
    </p>
  );
}

function outcomeText(outcome: Outcome | undefined, skip: string | null): string | null {
  if (skip) return `Skipped: ${skip}`;
  if (!outcome) return null;
  if (outcome.state === "waiting") return "Queued";
  if (outcome.state === "running") return "Sending…";
  if (outcome.state === "done") return "Done";
  return "Failed";
}

export function StrategyBulk({
  shown,
  selected,
  onSelectAll,
  onKeep,
  onChanged,
}: {
  shown: StrategyView[];
  selected: StrategyView[];
  onSelectAll: (all: boolean) => void;
  onKeep: (ids: number[]) => void;
  onChanged: () => void;
}) {
  const monitor = useMonitor();
  const [action, setAction] = useState<Action | null>(null);
  const [frozen, setFrozen] = useState<Step[] | null>(null);
  const [outcomes, setOutcomes] = useState<Map<number, Outcome>>(new Map());
  const [running, setRunning] = useState(false);
  const [flash, setFlash] = useState<string | null>(null);
  const panel = useRef<HTMLDivElement>(null);
  const sending = useRef(false);

  const count = selected.length;
  const open = action !== null && (frozen !== null || count > 0);
  const steps: Step[] = frozen ?? (action ? selected.map((view) => ({ view, skip: skipReason(action, view) })) : []);
  const apply = steps.filter((step) => !step.skip);
  const money = action ? apply.filter((step) => moneyAction(action, step.view)).length : 0;
  const finished = frozen !== null && !running;
  const failed = [...outcomes.values()].filter((outcome) => outcome.state === "failed").length;
  const done = [...outcomes.values()].filter((outcome) => outcome.state === "done").length;

  function close() {
    setAction(null);
    setFrozen(null);
    setOutcomes(new Map());
  }

  useEffect(() => {
    if (!open || running) return;
    function onKey(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      setAction(null);
      setFrozen(null);
      setOutcomes(new Map());
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, running]);

  useEffect(() => {
    if (action) panel.current?.focus({ preventScroll: true });
  }, [action]);

  useEffect(() => {
    if (!flash) return;
    const timer = window.setTimeout(() => setFlash(null), 6000);
    return () => window.clearTimeout(timer);
  }, [flash]);

  function choose(next: Action) {
    setFlash(null);
    setFrozen(null);
    setOutcomes(new Map());
    setAction(action === next ? null : next);
  }

  async function confirm() {
    if (!action || apply.length === 0 || sending.current) return;
    sending.current = true;
    const kind = action;
    const plan = steps;
    const queue = plan.filter((step) => !step.skip);
    const results = new Map<number, Outcome>(queue.map((step) => [step.view.id, { state: "waiting" }]));
    const set = (id: number, outcome: Outcome) => {
      results.set(id, outcome);
      setOutcomes(new Map(results));
    };
    setFrozen(plan);
    setOutcomes(new Map(results));
    setRunning(true);
    let next = 0;
    async function lane() {
      while (next < queue.length) {
        const step = queue[next];
        next += 1;
        set(step.view.id, { state: "running" });
        try {
          const note = await perform(kind, step.view);
          set(step.view.id, { state: "done", message: note ?? undefined });
        } catch (error) {
          set(step.view.id, { state: "failed", message: toApiError(error).message });
        }
      }
    }
    await Promise.all(Array.from({ length: Math.min(CONCURRENCY, queue.length) }, lane));
    sending.current = false;
    setRunning(false);
    onChanged();
    monitor.refresh();
    const failures = queue.filter((step) => results.get(step.view.id)?.state === "failed").map((step) => step.view.id);
    if (failures.length === 0) {
      onKeep([]);
      setFlash(DONE[kind](queue.length));
      close();
    } else {
      onKeep(failures);
    }
  }

  const active = count > 0 || open || flash !== null;
  const live = action === "start" && money > 0;

  return (
    <div className="bulk-bar" role="region" aria-label="Selected strategies" data-active={active || undefined}>
      <div className="bulk-bar-line">
        <SelectAll shown={shown.length} selected={count} onChange={onSelectAll}>
          <span>{count > 0 ? `${count} selected` : `Select all ${shown.length} shown`}</span>
        </SelectAll>
        {count > 0 && (
          <button type="button" className="link-button" disabled={running} onClick={() => onKeep([])}>
            Clear
          </button>
        )}
        {count > 0 && (
          <div className="bulk-actions" role="group" aria-label="Actions for the selected strategies">
            {ACTIONS.map((item) => (
              <Button
                key={item.action}
                size="sm"
                variant={item.danger ? "danger" : "secondary"}
                disabled={running}
                aria-expanded={action === item.action}
                aria-controls="bulk-confirm"
                onClick={() => choose(item.action)}
              >
                {item.label}
              </Button>
            ))}
          </div>
        )}
      </div>

      {open && action && (
        <div
          className="strat-confirm bulk-confirm"
          id="bulk-confirm"
          role="group"
          aria-label="Confirm"
          tabIndex={-1}
          ref={panel}
          data-danger={action === "stopexit" || undefined}
          data-live={live || undefined}
        >
          <div className="strat-confirm-text">
            <p className="strat-confirm-title">
              {apply.length === 0
                ? "Nothing to do: every selected strategy is skipped"
                : `${TITLE[action](apply.length)}${steps.length > apply.length ? ` · ${steps.length - apply.length} skipped` : ""}`}
            </p>
            {!frozen && money > 0 && (
              <p className="strat-confirm-money">
                {money < apply.length
                  ? `${money} of them trade real money.`
                  : money === 1
                    ? "It trades real money."
                    : `All ${money} trade real money.`}
              </p>
            )}
            {frozen && (
              <p className="bulk-summary" role="status">
                {running ? `Working: ${done + failed} of ${apply.length} finished.` : `${done} done, ${failed} failed.`}
                {finished && failed > 0 ? " The failed ones stay selected." : ""}
              </p>
            )}
            <ul className="bulk-items">
              {steps.map(({ view, skip }) => {
                const outcome = outcomes.get(view.id);
                const result = outcomeText(outcome, skip);
                return (
                  <li key={view.id} data-skip={skip ? "" : undefined} data-outcome={outcome?.state}>
                    <div className="bulk-item-head">
                      <strong>{view.name}</strong>
                      <StatusText view={view} />
                      {result && <span className="bulk-item-result">{result}</span>}
                    </div>
                    {!skip && !frozen && <Detail action={action} view={view} />}
                    {outcome?.message && (
                      <p className={outcome.state === "failed" ? "bulk-item-error" : "bulk-item-note"}>
                        {outcome.message}
                      </p>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
          <div className="strat-confirm-buttons">
            {finished ? (
              <Button size="sm" variant="secondary" onClick={close}>
                Close
              </Button>
            ) : (
              <>
                <Button size="sm" variant="ghost" onClick={close} disabled={running}>
                  Cancel
                </Button>
                <Button
                  size="sm"
                  variant={action === "stopexit" ? "danger" : live ? "secondary" : "primary"}
                  className={live ? "strat-start-live" : undefined}
                  busy={running}
                  disabled={apply.length === 0}
                  onClick={() => void confirm()}
                >
                  {apply.length === 0 ? "Nothing to send" : TITLE[action](apply.length)}
                </Button>
              </>
            )}
          </div>
        </div>
      )}

      {flash && !open && (
        <p className="strat-flash" role="status">
          {flash}
        </p>
      )}
    </div>
  );
}
