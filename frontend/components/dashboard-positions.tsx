"use client";

import type { LegRow } from "@/lib/api";
import { accountPnl, heldLots, legPnl, openOn, shortInstrument } from "@/lib/fills";
import { formatCount, formatPrice } from "@/lib/format";

import { AccountActions, LegRowActions } from "./leg-actions";
import { legCurrency, legUnit, lotsText } from "./leg-format";
import { Pnl } from "./strategy-badges";

function openSomewhere(leg: LegRow): boolean {
  return !leg.final && leg.accounts.some((account) => openOn(leg, account.account_id));
}

export function openPositions(legs: LegRow[], accountId: number | null): LegRow[] {
  return legs.filter((leg) => (accountId === null ? openSomewhere(leg) : openOn(leg, accountId)));
}

export function waitingLegs(legs: LegRow[]): LegRow[] {
  return legs.filter((leg) => leg.state === "WT" && !leg.final);
}

function waitText(leg: LegRow): string {
  const trigger = leg.wait_trigger;
  if (!trigger) return "waiting";
  return `waits ${trigger.direction === "up" ? "≥" : "≤"} ${formatPrice(trigger.value)}`;
}

function waitTitle(leg: LegRow): string {
  const trigger = leg.wait_trigger;
  const what = leg.cycle > 1 ? "Re-enters" : "Enters";
  if (!trigger) return `${leg.display}: waiting to enter`;
  const when = trigger.direction === "up" ? "rises to" : "falls to";
  return `${leg.display}: ${what} when the price ${when} ${formatPrice(trigger.value)}${leg.mark === null ? "" : `; now ${formatPrice(leg.mark)}`}`;
}

function WaitingLine({ leg, onChanged }: { leg: LegRow; onChanged: () => void }) {
  const unit = legUnit(leg);
  return (
    <span className="db-pos" role="listitem" data-waiting="">
      <span className={leg.side === "buy" ? "lt-side lt-buy" : "lt-side lt-sell"}>{leg.side === "buy" ? "B" : "S"}</span>
      <span className="db-pos-name" title={`${leg.display} · ${lotsText(leg.lots, unit)} · ${leg.name}`}>
        {shortInstrument(leg)}
        {leg.lots !== 1 && <span className="db-pos-qty"> ×{formatCount(leg.lots)}</span>}
      </span>
      <span className="db-pos-at db-pos-wait" title={waitTitle(leg)}>
        {waitText(leg)}
      </span>
      <span className="db-pos-acts">
        <LegRowActions leg={leg} onDone={() => onChanged()} compact />
      </span>
    </span>
  );
}

export function PositionList({
  legs,
  accountId,
  onChanged,
  empty = "—",
  showOpen = true,
  showWaiting = false,
}: {
  legs: LegRow[];
  accountId: number | null;
  onChanged: () => void;
  empty?: string;
  showOpen?: boolean;
  showWaiting?: boolean;
}) {
  const open = showOpen ? openPositions(legs, accountId) : [];
  const waiting = showWaiting ? waitingLegs(legs) : [];
  if (open.length === 0 && waiting.length === 0) return <span className="fills-none">{empty}</span>;
  return (
    <span className="db-pos-list" role="list">
      {open.map((leg) => {
        const account = accountId === null ? null : leg.accounts.find((item) => item.account_id === accountId);
        const unit = legUnit(leg);
        const lots = account ? heldLots(account) : leg.open_lots;
        const price = account ? account.entry_avg : leg.entry_price;
        const pnl = account ? accountPnl(leg, account) : legPnl(leg);
        const reference = account === null;
        const own = account !== null && account !== undefined && leg.accounts.length > 1;
        return (
          <span key={leg.uid} className="db-pos" role="listitem">
            <span className={leg.side === "buy" ? "lt-side lt-buy" : "lt-side lt-sell"}>
              {leg.side === "buy" ? "B" : "S"}
            </span>
            <span className="db-pos-name" title={`${leg.display} · ${lotsText(lots, unit)} · ${leg.name}`}>
              {shortInstrument(leg)}
              {lots !== 1 && <span className="db-pos-qty"> ×{formatCount(lots)}</span>}
            </span>
            <span
              className="db-pos-at"
              title={
                reference
                  ? `Reference entry ${formatPrice(leg.entry_price)}; each account fills at its own price`
                  : `Filled at an average of ${formatPrice(price)} in ${account?.label ?? ""}; reference ${formatPrice(leg.entry_price)}`
              }
            >
              {price === null ? "entering" : `${reference ? "ref" : "@"} ${formatPrice(price)}`}
            </span>
            <span className="db-pos-pnl">
              <Pnl value={pnl} currency={legCurrency(leg)} />
            </span>
            <span className="db-pos-acts">
              {own && account ? (
                <AccountActions leg={leg} account={account} onDone={() => onChanged()} />
              ) : (
                <LegRowActions leg={leg} onDone={() => onChanged()} compact />
              )}
            </span>
          </span>
        );
      })}
      {waiting.map((leg) => (
        <WaitingLine key={leg.uid} leg={leg} onChanged={onChanged} />
      ))}
    </span>
  );
}
