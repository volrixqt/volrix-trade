"use client";

import type { StreamAccount } from "@/lib/api";

const SEGMENT_LABEL: Record<string, string> = {
  NSE_FO: "NSE F&O",
  BSE_FO: "BSE F&O",
  MCX_FO: "MCX",
  NSE_EQ: "NSE cash",
  NSE_INDEX: "NSE indices",
  BSE_INDEX: "BSE indices",
  DELTA_FO: "Delta Exchange",
  DELTA_INDEX: "Delta indices",
};

export function segmentLabel(segment: string): string {
  return SEGMENT_LABEL[segment] ?? segment;
}

function segmentList(segments: string[], all: number): string {
  return segments.length >= all ? "" : ` (${segments.map(segmentLabel).join(", ")})`;
}

export function AccountTags({
  account,
  segments,
}: {
  account: Pick<StreamAccount, "no_oi" | "oi_unverified" | "verified" | "logged_in"> &
    Partial<Pick<StreamAccount, "recommended" | "caution">>;
  segments?: string[];
}) {
  const relevant = (list: string[]) => (segments ? list.filter((s) => segments.includes(s)) : list);
  const noOi = relevant(account.no_oi);
  const oiUnverified = relevant(account.oi_unverified);
  const all = segments ? segments.filter((s) => s.endsWith("_FO")).length : 3;
  return (
    <span className="tag-list">
      {!account.logged_in && <span className="tag tag-neutral">Logged out</span>}
      {account.recommended === false && (
        <span
          className="tag tag-warning"
          title={account.caution || "This broker's stream isn't recommended for live data."}
        >
          Not recommended
        </span>
      )}
      {noOi.length > 0 && (
        <span className="tag tag-danger" title="This broker's stream doesn't carry open interest.">
          No OI{segmentList(noOi, all)}
        </span>
      )}
      {oiUnverified.length > 0 && (
        <span className="tag tag-warning" title="Open interest is documented but not yet checked live.">
          OI unverified{segmentList(oiUnverified, all)}
        </span>
      )}
      {!account.verified && (
        <span
          className="tag tag-warning"
          title="The broker doesn't publish its stream limits; the capacity is a placeholder."
        >
          Limits unverified
        </span>
      )}
    </span>
  );
}

function meterLevel(used: number, capacity: number): "ok" | "high" | "full" {
  if (capacity === 0 || used >= capacity) return "full";
  return used / capacity >= 0.85 ? "high" : "ok";
}

export function Meter({
  used,
  capacity,
  label,
  reserved = 0,
}: {
  used: number;
  capacity: number;
  label: string;
  reserved?: number;
}) {
  const total = used + reserved;
  const share = capacity > 0 ? Math.min(used / capacity, 1) : 1;
  const rest = capacity > 0 ? Math.min(reserved / capacity, 1 - share) : 0;
  return (
    <div
      className="meter"
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={capacity}
      aria-valuenow={total}
    >
      {used > 0 || reserved === 0 ? (
        <span
          className="meter-fill"
          data-level={meterLevel(total, capacity)}
          style={{ width: `${Math.max(share * 100, used > 0 ? 1.5 : 0)}%` }}
        />
      ) : null}
      {reserved > 0 && (
        <span
          className="meter-fill meter-reserve"
          data-level={meterLevel(total, capacity)}
          style={{ width: `${Math.max(rest * 100, 1.5)}%` }}
        />
      )}
    </div>
  );
}
