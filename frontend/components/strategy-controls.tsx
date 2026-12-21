"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import {
  api,
  legsApi,
  strategiesApi,
  toApiError,
  type LegOut,
  type MarketCalendar,
  type StrategyControls as ControlsState,
} from "@/lib/api";
import { formatIstMoment } from "@/lib/format";
import { useMonitor } from "@/lib/monitor";

import { legUnit, lotsText } from "./leg-format";
import { ActionMenu } from "./strategy-menu";
import { calendarSegment, isActive, lots, PAPER_BROKER, plural, sizing, type StrategyView } from "./strategy-status";
import { Button } from "./ui";

type Panel = "start" | "stop" | "stopexit" | "restart" | "squareoff" | "delete" | null;
type Busy =
  | "start"
  | "stop"
  | "stopexit"
  | "restart"
  | "squareoff"
  | "squareoffpause"
  | "entries"
  | "delete"
  | null;

export function strategyActions(view: Pick<StrategyView, "state" | "desiredState" | "open" | "waiting" | "attention">) {
  const state = view.state || "stopped";
  const active = isActive(view);
  return {
    active,
    locked: active || view.desiredState === "running",
    canStart: !active || state === "crashed",
    canStop: state !== "stopping" && (active || view.desiredState === "running"),
    canRestart: state !== "stopping" && (active || state === "crashed"),
    canPause: active && state !== "stopping" && state !== "crashed",
    canSquareoff: view.open + view.waiting > 0 || view.attention > 0,
  };
}

function entryAccounts(view: StrategyView): string {
  return view.accounts
    .filter((account) => account.enabled && account.broker !== PAPER_BROKER)
    .map((account) => `${account.label} · ${sizing(account.multiplier)}`)
    .join(", ");
}

export function heldOn(view: StrategyView): string {
  const held = view.accounts.filter((account) => (account.openLots ?? 0) > 0);
  if (held.length === 0) return view.accounts.map((account) => account.label).join(", ") || "its accounts";
  return held
    .map((account) => `${account.label} (${lots(account.openLots ?? 0)} open lot${account.openLots === 1 ? "" : "s"})`)
    .join(", ");
}

function useMarketNote(view: StrategyView, enabled: boolean): string | null {
  const [note, setNote] = useState<string | null>(null);
  const segment = calendarSegment(view);
  useEffect(() => {
    if (!enabled || !segment) return;
    let active = true;
    api<MarketCalendar>("/calendar?days=1").then(
      (calendar) => {
        const now = calendar.now.find((item) => item.segment === segment);
        if (!active || !now || now.open) return;
        setNote(
          `Market closed. It waits and trades from the next session${now.next_open ? ` (${formatIstMoment(now.next_open)})` : ""}.`,
        );
      },
      () => undefined,
    );
    return () => {
      active = false;
      setNote(null);
    };
  }, [enabled, segment]);
  return enabled ? note : null;
}

export function useOpenLegs(strategyId: number, enabled: boolean): LegOut[] | null {
  const [legs, setLegs] = useState<LegOut[] | null>(null);
  useEffect(() => {
    if (!enabled) return;
    let active = true;
    legsApi.list({ strategy_id: strategyId, status: "open" }).then(
      (data) => {
        if (active) setLegs(data.legs.filter((leg) => !leg.final));
      },
      () => {
        if (active) setLegs([]);
      },
    );
    return () => {
      active = false;
      setLegs(null);
    };
  }, [enabled, strategyId]);
  return enabled ? legs : null;
}

function held(leg: LegOut) {
  return leg.accounts.filter((account) => account.entered - account.exited > 0);
}

function ruleText(leg: LegOut): string {
  const rules = [leg.sl?.isSL && "Stop-loss", leg.target?.isTarget && "target", leg.trail?.isTrailSL && "trailing"]
    .filter((rule): rule is string => Boolean(rule))
    .map((rule, index) => (index === 0 ? rule.charAt(0).toUpperCase() + rule.slice(1) : rule));
  if (rules.length === 0) return "No stop-loss, target or trailing rule";
  const last = rules.pop();
  return `${rules.length ? `${rules.join(", ")} and ${last}` : last} ${rules.length ? "keep" : "keeps"} running`;
}

const BROKER_STOP: Record<string, string> = {
  working: "resting at the broker",
  placing: "being placed",
  chasing: "being chased",
  watching: "watched by Volrix only",
};

function brokerStop(leg: LegOut): { text: string; resting: boolean } | null {
  const accounts = held(leg);
  if (accounts.length === 0) return null;
  if (!leg.execution?.sl_order?.enabled) return { text: "no broker stop order", resting: false };
  const parts = accounts.map((account) => {
    const state = BROKER_STOP[account.stop_state ?? ""] ?? "none resting";
    return accounts.length > 1 ? `${account.label} ${state}` : state;
  });
  return {
    text: `broker stop order ${parts.join(", ")}`,
    resting: accounts.some((account) => account.stop_state === "working"),
  };
}

export function LegLines({ legs, stop }: { legs: LegOut[] | null; stop?: boolean }) {
  if (legs === null) return <p className="strat-confirm-legs-note">Loading the legs…</p>;
  if (legs.length === 0) return null;
  const waiting = legs.filter((leg) => leg.state === "WT").length;
  return (
    <>
      <ul className="strat-confirm-legs">
        {legs.map((leg) => {
          const broker = stop ? brokerStop(leg) : null;
          return (
            <li key={leg.uid}>
              <span data-side={leg.side}>{leg.side === "buy" ? "Buy" : "Sell"}</span>{" "}
              {lotsText(leg.lots, legUnit(leg))} <strong>{leg.display}</strong>
              <small>
                {leg.name}
                {leg.state === "WT" ? " · waiting to enter" : ""}
                {leg.mode === "live" ? " · live" : " · paper"}
              </small>
              {stop && (
                <span className="strat-confirm-leg-rules">
                  {ruleText(leg)}
                  {broker && (
                    <>
                      {" · "}
                      <span data-resting={broker.resting || undefined}>{broker.text}</span>
                    </>
                  )}
                </span>
              )}
            </li>
          );
        })}
      </ul>
      <p className="strat-confirm-legs-total">
        Total: {plural(legs.length, "leg")}
        {waiting > 0 ? ` (${legs.length - waiting} open, ${waiting} waiting)` : ""}
      </p>
    </>
  );
}

export function StrategyControls({
  view,
  layout,
  onChanged,
  editHref,
}: {
  view: StrategyView;
  layout: "row" | "page";
  onChanged: () => void;
  editHref?: string;
}) {
  const [panel, setPanel] = useState<Panel>(null);
  const [fresh, setFresh] = useState(false);
  const [busy, setBusy] = useState<Busy>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const monitor = useMonitor();
  const router = useRouter();
  const marketNote = useMarketNote(view, panel === "start" || panel === "restart");

  const actions = strategyActions(view);
  const live = view.mode === "live";
  const { open, waiting } = view;
  const legs = open + waiting;
  const openLegs = useOpenLegs(view.id, (panel === "stop" || panel === "stopexit" || panel === "squareoff") && legs > 0);
  const id = `strategy-${view.id}-${layout}`;

  useEffect(() => {
    if (!done) return;
    const timer = window.setTimeout(() => setDone(null), 5000);
    return () => window.clearTimeout(timer);
  }, [done]);

  function show(next: Exclude<Panel, null>) {
    setFailure(null);
    setDone(null);
    setFresh(false);
    setPanel(panel === next ? null : next);
  }

  function changed() {
    onChanged();
    monitor.refresh();
  }

  async function pauseEntries(paused: boolean) {
    return api<ControlsState>(`/strategies/${view.id}/entries`, { body: { paused } });
  }

  async function run(kind: Exclude<Busy, null | "entries">) {
    setBusy(kind);
    setFailure(null);
    setDone(null);
    try {
      if (kind === "start") await strategiesApi.start(view.id, fresh);
      if (kind === "stop") await strategiesApi.stop(view.id, false);
      if (kind === "stopexit") {
        await strategiesApi.stop(view.id, true);
        if (legs > 0) setDone(`Stopping. Exits sent for ${plural(legs, "leg")}.`);
      }
      if (kind === "restart") await strategiesApi.restart(view.id, fresh);
      if (kind === "delete") {
        await strategiesApi.remove(view.id);
        setPanel(null);
        if (layout === "page") router.push("/strategies");
        changed();
        return;
      }
      if (kind === "squareoff" || kind === "squareoffpause") {
        if (kind === "squareoffpause") await pauseEntries(true);
        const result = await strategiesApi.squareoff(view.id);
        setDone(
          `Exit sent for ${plural(result.legs.length, "leg")}.` +
            (kind === "squareoffpause" ? " Entries paused." : " It keeps running."),
        );
      }
      setPanel(null);
      changed();
    } catch (error) {
      setFailure(toApiError(error).message);
    } finally {
      setBusy(null);
    }
  }

  async function toggleEntries() {
    setBusy("entries");
    setFailure(null);
    setDone(null);
    setPanel(null);
    try {
      const result = await pauseEntries(!view.entriesPaused);
      setDone(
        result.note ||
          (result.entries_paused ? "Entries paused. Stops, targets and exits continue." : "Entries resumed."),
      );
      changed();
    } catch (error) {
      setFailure(toApiError(error).message);
    } finally {
      setBusy(null);
    }
  }

  const primary = actions.active ? (
    <Button
      size="sm"
      variant="secondary"
      className="strat-primary"
      disabled={!actions.canStop || busy !== null}
      busy={busy === "stop" || busy === "stopexit"}
      aria-expanded={panel === "stop"}
      aria-controls={`${id}-panel`}
      onClick={() => show("stop")}
    >
      Stop strategy…
    </Button>
  ) : (
    <Button
      size="sm"
      variant={live ? "secondary" : "primary"}
      className={live ? "strat-primary strat-start-live" : "strat-primary"}
      data-mode={view.mode}
      disabled={!actions.canStart || busy !== null}
      busy={busy === "start"}
      aria-expanded={panel === "start"}
      aria-controls={`${id}-panel`}
      onClick={() => show("start")}
    >
      {live ? "Start live" : "Start"}
    </Button>
  );

  const pauseLabel = view.entriesPaused ? "Resume entries" : "Pause entries";
  const enabled = view.accounts.filter((account) => account.enabled);
  const paperOnly = enabled.filter((account) => account.broker === PAPER_BROKER);
  const disabled = view.accounts.filter((account) => !account.enabled);
  const loggedOut = enabled.filter((account) => !account.loggedIn);
  const legWords = [open > 0 ? plural(open, "open leg") : "", waiting > 0 ? `${waiting} waiting` : ""]
    .filter(Boolean)
    .join(" and ");

  return (
    <>
      <div className="strat-actions">
        {layout === "page" && (
          <>
            {actions.canPause && (
              <Button size="sm" variant="ghost" busy={busy === "entries"} onClick={() => void toggleEntries()}>
                {pauseLabel}
              </Button>
            )}
            <Button
              size="sm"
              variant="ghost"
              disabled={!actions.canSquareoff || busy !== null}
              aria-expanded={panel === "squareoff"}
              onClick={() => show("squareoff")}
            >
              Square off
            </Button>
          </>
        )}
        {primary}
        <ActionMenu
          label={`More actions for ${view.name}`}
          disabled={busy !== null}
          items={[
            { label: pauseLabel, onSelect: () => void toggleEntries(), hidden: layout === "page" || !actions.canPause },
            { label: "Restart…", onSelect: () => show("restart"), hidden: !actions.canRestart },
            {
              label: "Square off…",
              onSelect: () => show("squareoff"),
              danger: true,
              hidden: layout === "page" || !actions.canSquareoff,
            },
            {
              label: "Stop and square off…",
              onSelect: () => show("stopexit"),
              danger: true,
              hidden: !actions.canStop && legs === 0,
            },
            { label: "Open", href: `/strategies/${view.id}`, hidden: layout === "page" },
            { label: "Edit", href: editHref ?? `/strategies/${view.id}`, hidden: !editHref },
            { label: "Delete…", onSelect: () => show("delete"), danger: true },
          ]}
        />
      </div>

      {(panel || failure || done) && (
        <div className="strat-confirm-slot">
          {panel && (
            <div
              className="strat-confirm"
              id={`${id}-panel`}
              role="group"
              aria-label="Confirm"
              data-danger={panel === "squareoff" || panel === "stopexit" || panel === "delete" || undefined}
              data-live={(panel === "start" && live) || undefined}
            >
              {panel === "start" && (
                <>
                  <div className="strat-confirm-text">
                    <p className="strat-confirm-title">
                      Start {live ? "live" : "on paper"}: {view.name}
                    </p>
                    {live ? (
                      <>
                        <p className="strat-confirm-money">Starts trading real money on these accounts:</p>
                        <StartAccounts view={view} />
                      </>
                    ) : paperOnly.length > 0 ? (
                      <p>
                        Simulated orders on {paperOnly.map((account) => `${account.label} · ${sizing(account.multiplier)}`).join(", ")}
                        ; no real money.
                      </p>
                    ) : (
                      <p className="strat-confirm-warn">
                        No account takes new entries. Link the Paper account or a broker account before starting.
                      </p>
                    )}
                    {live && loggedOut.length > 0 && (
                      <p className="strat-confirm-warn">
                        {loggedOut.map((account) => account.label).join(", ")}{" "}
                        {loggedOut.length === 1 ? "is" : "are"} logged out: orders there fail until you log in.
                      </p>
                    )}
                    {live && disabled.length > 0 && enabled.length === 0 && (
                      <p>Takes no new entries on: {disabled.map((account) => account.label).join(", ")}.</p>
                    )}
                    {marketNote && <p>{marketNote}</p>}
                  </div>
                  {legs > 0 && <FreshChoice id={`${id}-start`} fresh={fresh} onChange={setFresh} legs={legs} />}
                  <div className="strat-confirm-buttons">
                    <Button size="sm" variant="ghost" onClick={() => setPanel(null)} disabled={busy !== null}>
                      Cancel
                    </Button>
                    <Button
                      size="sm"
                      variant={live ? "secondary" : "primary"}
                      className={live ? "strat-start-live" : undefined}
                      busy={busy === "start"}
                      onClick={() => void run("start")}
                    >
                      {fresh ? (live ? "Start live, fresh" : "Start fresh") : live ? "Start live" : "Start"}
                    </Button>
                  </div>
                </>
              )}

              {panel === "stop" && (
                <>
                  <div className="strat-confirm-text">
                    <p className="strat-confirm-title">Stop strategy: {view.name}</p>
                    {legs === 0 ? (
                      <p>It has no open legs, so nothing stays open. It takes no new entries until you start it again.</p>
                    ) : (
                      <>
                        <p>
                          <strong className="strat-confirm-key">Positions stay open.</strong> {legWords}{" "}
                          {legs === 1 ? "stays" : "stay"} on {heldOn(view)}.
                        </p>
                        <ul className="strat-confirm-facts">
                          <li data-keeps>
                            Stop-loss, target and trailing rules keep running in the leg handler on live ticks.
                          </li>
                          {view.accounts.length > 0 && (
                            <li data-keeps>
                              A broker stop-loss order stays where one is resting; each leg below says whether it has
                              one.
                            </li>
                          )}
                          <li>The strategy&apos;s own exit signals stop: it no longer exits these legs by its rules.</li>
                          <li>It takes no new entries until you start it again.</li>
                        </ul>
                        <LegLines legs={openLegs} stop />
                      </>
                    )}
                  </div>
                  <div className="strat-confirm-buttons">
                    <Button
                      size="sm"
                      variant="ghost"
                      className={legs > 0 ? "strat-confirm-cancel" : undefined}
                      onClick={() => setPanel(null)}
                      disabled={busy !== null}
                    >
                      Cancel
                    </Button>
                    {legs > 0 && (
                      <Button
                        size="sm"
                        variant={live ? "danger" : "secondary"}
                        className="strat-confirm-even"
                        busy={busy === "stopexit"}
                        disabled={busy !== null}
                        onClick={() => void run("stopexit")}
                      >
                        Stop and exit positions
                      </Button>
                    )}
                    <Button
                      size="sm"
                      variant={legs > 0 ? "secondary" : "primary"}
                      className={legs > 0 ? "strat-confirm-even" : undefined}
                      busy={busy === "stop"}
                      disabled={busy !== null}
                      onClick={() => void run("stop")}
                    >
                      {legs > 0 ? `Stop, keep ${legs} open` : "Stop strategy"}
                    </Button>
                  </div>
                </>
              )}

              {panel === "stopexit" && (
                <>
                  <div className="strat-confirm-text">
                    <p className="strat-confirm-title">Stop and square off: {view.name}</p>
                    <ul className="strat-confirm-facts">
                      <li>
                        {actions.canStop
                          ? "Stops the strategy: no new entries and no exit signals until you start it again."
                          : "The strategy is already stopped and stays stopped."}
                      </li>
                      <li>
                        {waiting > 0
                          ? `Cancels ${plural(waiting, "waiting leg")} and their pending entry orders.`
                          : "Cancels any pending entry order."}
                      </li>
                      {open > 0 && (
                        <li>
                          Exits {plural(open, "open leg")} at market on {heldOn(view)}.
                        </li>
                      )}
                    </ul>
                    {open === 0 && <p>It has no open legs, so no position is exited.</p>}
                    {live && open > 0 && (
                      <p className="strat-confirm-money">
                        Live money: exit orders go to the broker at market
                        {paperOnly.length > 0 ? " (simulated on Paper)." : "."}
                      </p>
                    )}
                    {legs > 0 && <LegLines legs={openLegs} />}
                  </div>
                  <div className="strat-confirm-buttons">
                    <Button size="sm" variant="ghost" onClick={() => setPanel(null)} disabled={busy !== null}>
                      Cancel
                    </Button>
                    <Button
                      size="sm"
                      variant="danger"
                      busy={busy === "stopexit"}
                      disabled={busy !== null}
                      onClick={() => void run("stopexit")}
                    >
                      Stop and square off
                    </Button>
                  </div>
                </>
              )}

              {panel === "delete" && (
                <>
                  <div className="strat-confirm-text">
                    <p className="strat-confirm-title">Delete {view.name}</p>
                    {actions.locked || legs > 0 ? (
                      <p>
                        {actions.locked ? "Stop it" : "Square off its legs"}
                        {actions.locked && legs > 0 ? " and square off its legs" : ""} first; a strategy is deleted
                        only when it&apos;s stopped with no open or waiting legs.
                      </p>
                    ) : (
                      <p>Its code, settings, past runs, trades and logs are deleted. This can&apos;t be undone.</p>
                    )}
                  </div>
                  <div className="strat-confirm-buttons">
                    <Button size="sm" variant="ghost" onClick={() => setPanel(null)} disabled={busy !== null}>
                      Cancel
                    </Button>
                    {!actions.locked && legs === 0 && (
                      <Button size="sm" variant="danger" busy={busy === "delete"} onClick={() => void run("delete")}>
                        Delete
                      </Button>
                    )}
                  </div>
                </>
              )}

              {panel === "restart" && (
                <>
                  <div className="strat-confirm-text">
                    <p className="strat-confirm-title">Restart {view.name}</p>
                    <p>Stops and starts again with the saved code, as a new run.</p>
                    {live && enabled.length > 0 && (
                      <p className="strat-confirm-money">Trades real money on: {entryAccounts(view)}</p>
                    )}
                    {marketNote && <p>{marketNote}</p>}
                  </div>
                  {legs > 0 && <FreshChoice id={`${id}-restart`} fresh={fresh} onChange={setFresh} legs={legs} />}
                  <div className="strat-confirm-buttons">
                    <Button size="sm" variant="ghost" onClick={() => setPanel(null)} disabled={busy !== null}>
                      Cancel
                    </Button>
                    <Button size="sm" variant="primary" busy={busy === "restart"} onClick={() => void run("restart")}>
                      {fresh ? "Restart fresh" : "Restart"}
                    </Button>
                  </div>
                </>
              )}

              {panel === "squareoff" && (
                <>
                  <div className="strat-confirm-text">
                    <p className="strat-confirm-title">Square off {view.name}</p>
                    <p>
                      {open > 0 && <>Exits {plural(open, "open leg")} at market</>}
                      {waiting > 0 && (
                        <>
                          {open > 0 ? " and cancels " : "Cancels "}
                          {plural(waiting, "waiting leg")}
                        </>
                      )}
                      {legs === 0 && "Clears the legs that need attention"} on {heldOn(view)}
                      {live ? (paperOnly.length > 0 ? ", with real orders (simulated on Paper)." : ", with real orders.") : ", simulated on Paper."}
                    </p>
                    <LegLines legs={openLegs} />
                    {actions.active ? (
                      <p>
                        <strong className="strat-confirm-key">The strategy keeps running</strong>
                        {view.entriesPaused
                          ? ". Entries are paused, so it enters again only after you resume them."
                          : " and may enter again on its next signal. Pause entries too to prevent that."}
                      </p>
                    ) : (
                      <p>The strategy is stopped, so it won&apos;t enter again.</p>
                    )}
                  </div>
                  <div className="strat-confirm-buttons">
                    <Button size="sm" variant="ghost" onClick={() => setPanel(null)} disabled={busy !== null}>
                      Cancel
                    </Button>
                    {actions.canPause && !view.entriesPaused && (
                      <Button
                        size="sm"
                        variant="danger"
                        busy={busy === "squareoffpause"}
                        disabled={busy !== null}
                        onClick={() => void run("squareoffpause")}
                      >
                        Square off and pause entries
                      </Button>
                    )}
                    <Button
                      size="sm"
                      variant={actions.canPause && !view.entriesPaused ? "secondary" : "danger"}
                      busy={busy === "squareoff"}
                      disabled={busy !== null}
                      onClick={() => void run("squareoff")}
                    >
                      {actions.active && !view.entriesPaused ? "Square off, keep running" : "Square off"}
                    </Button>
                  </div>
                </>
              )}
            </div>
          )}
          {failure && (
            <p className="strat-flash" data-tone="danger" role="alert">
              {failure}
            </p>
          )}
          {done && !panel && (
            <p className="strat-flash" role="status">
              {done}
            </p>
          )}
        </div>
      )}
    </>
  );
}

export function StartAccounts({ view }: { view: StrategyView }) {
  return (
    <table className="strat-start-accounts">
      <thead>
        <tr>
          <th scope="col">Account</th>
          <th scope="col">Session</th>
          <th scope="col">Resulting lots</th>
        </tr>
      </thead>
      <tbody>
        {view.accounts.map((account) => (
          <tr key={account.id} data-off={!account.enabled || undefined}>
            <td>
              {account.label}
              {account.broker === PAPER_BROKER ? " (simulated)" : ""}
            </td>
            <td data-tone={account.loggedIn ? "ok" : "warn"}>{account.loggedIn ? "Logged in" : "Logged out"}</td>
            <td>
              {account.enabled
                ? `${account.multiplier} lot${account.multiplier === 1 ? "" : "s"} per strategy lot`
                : "No new entries"}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function FreshChoice({
  id,
  fresh,
  onChange,
  legs,
}: {
  id: string;
  fresh: boolean;
  onChange: (fresh: boolean) => void;
  legs: number;
}) {
  return (
    <div className="strat-choice" role="radiogroup" aria-label="Open legs">
      <label>
        <input type="radio" name={`${id}-fresh`} checked={!fresh} onChange={() => onChange(false)} />
        <span>
          Continue managing {plural(legs, "open leg")}
          <small>The new run picks them up.</small>
        </span>
      </label>
      <label>
        <input type="radio" name={`${id}-fresh`} checked={fresh} onChange={() => onChange(true)} />
        <span>
          Start fresh
          <small>Those legs stay with the leg handler, stops included; manage them on Positions.</small>
        </span>
      </label>
    </div>
  );
}
