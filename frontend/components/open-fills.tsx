"use client";

import type { LegRow } from "@/lib/api";
import { openOn, shortInstrument } from "@/lib/fills";
import { formatPrice } from "@/lib/format";

export function OpenFills({ legs, accountId, empty = "No open legs" }: { legs: LegRow[]; accountId: number; empty?: string }) {
  const open = legs.filter((leg) => openOn(leg, accountId));
  if (open.length === 0) return <span className="fills-none">{empty}</span>;
  return (
    <span className="fills">
      {open.map((leg) => {
        const account = leg.accounts.find((item) => item.account_id === accountId);
        const price = account?.entry_avg ?? null;
        return (
          <span
            key={leg.uid}
            className="fills-item"
            title={`${leg.display}: ${leg.side === "buy" ? "bought" : "sold"} ${account?.entered ?? 0} at ${formatPrice(price)} in ${account?.label ?? ""}; reference ${formatPrice(leg.entry_price)}`}
          >
            <span className={leg.side === "buy" ? "lt-side lt-buy" : "lt-side lt-sell"}>{leg.side === "buy" ? "B" : "S"}</span>
            {shortInstrument(leg)}
            <span className="fills-at">{price === null ? "entering" : `@ ${formatPrice(price)}`}</span>
          </span>
        );
      })}
    </span>
  );
}
