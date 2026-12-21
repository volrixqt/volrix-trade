import type {
  LegAccount,
  LegAccountLevels,
  LegAccountStatus,
  LegExitReason,
  LegOut,
  LegPhase,
  LegReentry,
  LegSl,
  LegTarget,
  LegTrail,
  LegWait,
  LevelsCheck,
  SlRule,
  TargetRule,
} from "@/lib/api";
import { type Currency, currencySign, formatCoins, formatCount, formatPrice } from "@/lib/format";

import type { Tone } from "./ui";

export const PHASE: Record<LegPhase, { tone: Tone; label: string }> = {
  waiting: { tone: "info", label: "Waiting" },
  entering: { tone: "info", label: "Entering" },
  open: { tone: "success", label: "Open" },
  exiting: { tone: "info", label: "Exiting" },
  closed: { tone: "neutral", label: "Closed" },
  failed: { tone: "danger", label: "Failed" },
  attention: { tone: "danger", label: "Needs attention" },
};

export const ACCOUNT_STATUS: Record<LegAccountStatus, { tone: Tone; label: string }> = {
  entering: { tone: "info", label: "Entering" },
  open: { tone: "success", label: "Open" },
  exiting: { tone: "info", label: "Exiting" },
  closed: { tone: "neutral", label: "Closed" },
  failed: { tone: "danger", label: "Entry failed" },
  exit_failed: { tone: "danger", label: "Exit failed" },
};

export function accountStatus(account: { status: LegAccountStatus; entered: number; error: string | null }): {
  tone: Tone;
  label: string;
} {
  if (account.status === "failed" && account.entered <= 0 && /rejected/i.test(account.error ?? "")) {
    return { tone: "danger", label: "Entry rejected" };
  }
  return ACCOUNT_STATUS[account.status] ?? { tone: "neutral", label: account.status };
}

export const EXIT_REASON: Record<LegExitReason, string> = {
  sl: "Stop-loss hit",
  target: "Target hit",
  strategy: "Exited by the strategy",
  manual: "Exited by hand",
  squareoff: "Squared off",
  expiry: "Expiry cutoff",
  session: "Session end",
  rejected: "Every entry rejected",
  cancelled: "Wait cancelled",
};

export function exitReasonLabel(reason: string | null): string | null {
  if (!reason) return null;
  return EXIT_REASON[reason as LegExitReason] ?? reason;
}

export type LegUnit = "lots" | "shares" | "contracts";

const SINGULAR: Record<LegUnit, string> = { lots: "lot", shares: "share", contracts: "contract" };

export function isDeltaKey(key: string | null | undefined): boolean {
  return /^DELTA_(FO|INDEX):/.test(key ?? "");
}

export function legUnit(leg: Pick<LegOut, "instrument">): LegUnit {
  if (isDeltaKey(leg.instrument)) return "contracts";
  return /_EQ:/.test(leg.instrument) ? "shares" : "lots";
}

export function lotsText(count: number, unit: LegUnit): string {
  return `${formatCount(count)} ${count === 1 ? SINGULAR[unit] : unit}`;
}

export function legCurrency(leg: Pick<LegOut, "instrument"> & { currency?: string | null }): Currency {
  if (leg.currency === "USD" || leg.currency === "INR") return leg.currency;
  return isDeltaKey(leg.instrument) ? "USD" : "INR";
}

export function legCoin(leg: Pick<LegOut, "symbol" | "underlying">): string {
  const named = /^(BTC|ETH)/.exec(leg.symbol ?? "");
  if (named) return named[1];
  if (leg.underlying === "DELTA_INDEX:2") return "ETH";
  return "BTC";
}

export function coinsText(leg: Pick<LegOut, "symbol" | "underlying" | "lot_size">, contracts: number): string {
  return `${formatCoins(Number((contracts * leg.lot_size).toPrecision(12)))} ${legCoin(leg)}`;
}

export function levelsFromFill(leg: Pick<LegOut, "execution">): boolean {
  return leg.execution.levels_from === "fill";
}

export const LEVELS_CHECK: Record<LevelsCheck, { label: string; help: string }> = {
  close: { label: "Candle close", help: "Checked when each 1-minute candle closes; the exit goes out then." },
  tick: { label: "Every tick", help: "Checked on every price." },
  broker: {
    label: "At the broker",
    help: "A stop order rests at your broker and the broker triggers it; the target is checked on every price.",
  },
};

export function legLevelsCheck(leg: Pick<LegOut, "check" | "execution">): LevelsCheck {
  if (leg.check !== "tick") return "close";
  return leg.execution.sl_order?.enabled ? "broker" : "tick";
}

export function accountLevelsText(levels: LegAccountLevels): string {
  const stop = levels.primary_sl !== null ? levels.sl_levels[levels.primary_sl] : levels.sl_levels[0];
  const target = levels.target_levels[0];
  const parts = [`entry ${formatPrice(levels.entry)}`];
  if (stop) parts.push(`stop ${formatPrice(stop.value)}${stop.isSpot ? " underlying" : ""}`);
  if (target) parts.push(`target ${formatPrice(target.value)}${target.isSpot ? " underlying" : ""}`);
  return parts.join(" · ");
}

export function accountExitText(account: LegAccount): string | null {
  const reason = account.levels?.exit_reason ?? account.exit_reason;
  if (reason === "sl") return "Closed by its stop-loss";
  if (reason === "target") return "Closed by its target";
  return null;
}

export function held(account: Pick<LegAccount, "entered" | "exited">): number {
  return Math.max(0, account.entered - account.exited);
}

export function joinAnd(parts: string[]): string {
  if (parts.length <= 1) return parts.join("");
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

export function isPaper(leg: Pick<LegOut, "mode">): boolean {
  return leg.mode !== "live";
}

export function exitPlan(leg: LegOut): string {
  const unit = legUnit(leg);
  if (leg.state === "WT") return "Cancels the waiting leg; nothing has been entered yet.";
  const parts = leg.accounts.filter((account) => held(account) > 0).map((account) => `${lotsText(held(account), unit)} in ${account.label}`);
  const paper = isPaper(leg) ? " (paper: simulated, no real order)" : " at market";
  if (parts.length === 0) return "Nothing is filled yet; the leg is closed in every account.";
  return `Exits ${joinAnd(parts)}${paper}.`;
}

export function partialPlan(leg: LegOut, lots: number): string {
  const unit = legUnit(leg);
  const parts = leg.accounts.map((account) => `${lotsText(lots * account.multiplier, unit)} in ${account.label}`);
  return `Exits ${joinAnd(parts)}${isPaper(leg) ? " (paper: simulated, no real order)" : " at market"}; the rest stays managed.`;
}

export function slRules(sl: LegSl | null | undefined): SlRule[] {
  if (!sl || !sl.isSL) return [];
  if (sl.SLs && sl.SLs.length > 0) return sl.SLs;
  if (sl.SLon && sl.SLvalue !== undefined && sl.SLvalue !== null) return [{ SLon: sl.SLon, SLvalue: sl.SLvalue }];
  return [];
}

export function targetRules(target: LegTarget | null | undefined): TargetRule[] {
  if (!target || !target.isTarget) return [];
  if (target.targets && target.targets.length > 0) return target.targets;
  if (target.targetOn && target.targetValue !== undefined && target.targetValue !== null) {
    return [{ targetOn: target.targetOn, targetValue: target.targetValue }];
  }
  return [];
}

export function ruleTypes(currency: Currency = "INR"): { value: string; label: string }[] {
  return [
    { value: "%", label: "% from entry" },
    { value: "val", label: "Points from entry" },
    { value: "fix", label: "Fixed price" },
    { value: "mtm", label: `MTM (${currencySign(currency)} on the leg)` },
    { value: "spot_%", label: "Underlying % move" },
    { value: "spot_fix", label: "Underlying points move" },
    { value: "spot_val", label: "Underlying at a level" },
  ];
}

export const RULE_TYPES = ruleTypes("INR");

export function describeRule(on: string, value: number, currency: Currency = "INR"): string {
  switch (on) {
    case "%":
      return `${value}% from entry`;
    case "val":
      return `${value} points from entry`;
    case "fix":
      return `at ${formatPrice(value)}`;
    case "mtm":
      return `MTM ${currencySign(currency)}${currency === "USD" ? Math.abs(value).toLocaleString("en-US", { maximumFractionDigits: 4 }) : formatPrice(Math.abs(value))}`;
    case "spot_%":
      return `underlying moves ${value}%`;
    case "spot_fix":
      return `underlying moves ${value} points`;
    case "spot_val":
      return `underlying at ${formatPrice(value)}`;
    default:
      return `${on} ${value}`;
  }
}

export function describeTrail(trail: LegTrail | null | undefined): string {
  if (!trail || !trail.isTrailSL) return "Off";
  const unit = trail.trailSLon === "%" ? "%" : " points";
  return `Every ${trail.trailSL_X ?? 0}${unit} in favour moves the stop ${trail.trailSL_Y ?? 0}${unit}`;
}

export function describeWait(wait: LegWait | null | undefined): string {
  if (!wait || !wait.isWT) return "Off: enters at once";
  const value = wait.wtVal ?? 0;
  switch (wait.wtOn) {
    case "val-up":
      return `Enters when the price rises ${value} points`;
    case "val-down":
      return `Enters when the price falls ${value} points`;
    case "Fixval-up":
      return `Enters when the price rises to ${formatPrice(value)}`;
    case "Fixval-down":
      return `Enters when the price falls to ${formatPrice(value)}`;
    case "%val-up":
      return `Enters when the price rises ${value}%`;
    case "%val-down":
      return `Enters when the price falls ${value}%`;
    default:
      return `${wait.wtOn ?? "Wait"} ${value}`;
  }
}

export function describeReentry(reentry: LegReentry | null | undefined, frozen: boolean): string {
  if (!reentry || !reentry.isReEntry) return "Off";
  const left = reentry.reEntryMaxNo ?? 0;
  const how = reentry.reEntryOn === "asap" ? "at once" : `${reentry.reEntryOn ?? ""}${reentry.reEntryVal ? ` ${reentry.reEntryVal}` : ""}`;
  return `${how}, ${left} left${frozen ? " (stopped by hand)" : ""}`;
}
