import type { LegRow, LegRowAccount } from "./api";

const DIGITS: Record<string, number> = { INR: 2, USD: 4 };

function round(value: number, currency: string | null | undefined): number {
  const factor = 10 ** (DIGITS[currency ?? "INR"] ?? 2);
  return Math.round(value * factor) / factor;
}

export function heldLots(account: Pick<LegRowAccount, "entered" | "exited">): number {
  return Math.max(0, account.entered - account.exited);
}

function sign(leg: Pick<LegRow, "side">): number {
  return leg.side === "sell" ? -1 : 1;
}

export function neverFilled(leg: Pick<LegRow, "final">, account: LegRowAccount): boolean {
  return (
    account.entered <= 0 &&
    account.exited <= 0 &&
    (leg.final || account.status === "failed" || account.status === "closed")
  );
}

export function nothingFilled(leg: LegRow): boolean {
  return leg.accounts.length > 0 && leg.accounts.every((account) => neverFilled(leg, account));
}

export function accountBooked(leg: LegRow, account: LegRowAccount): number {
  if (account.exited <= 0 || account.entry_avg === null || account.exit_avg === null) return 0;
  return round(sign(leg) * (account.exit_avg - account.entry_avg) * account.exited * (leg.lot_size || 1), leg.currency);
}

export function accountOpen(leg: LegRow, account: LegRowAccount): number | null {
  const held = heldLots(account);
  if (held <= 0) return 0;
  if (account.open_pnl !== null) return account.open_pnl;
  if (leg.mark === null || account.entry_avg === null) return null;
  return round(sign(leg) * (leg.mark - account.entry_avg) * held * (leg.lot_size || 1), leg.currency);
}

export function accountPnl(leg: LegRow, account: LegRowAccount): number | null {
  if (neverFilled(leg, account)) return 0;
  if (account.fill_pnl !== undefined) return account.fill_pnl;
  if (account.entered <= 0) return null;
  const open = accountOpen(leg, account);
  return open === null ? null : round(accountBooked(leg, account) + open, leg.currency);
}

export function legPnl(leg: LegRow): number | null {
  if (nothingFilled(leg)) return 0;
  if (leg.fill_pnl !== undefined) return leg.fill_pnl;
  const filled = leg.accounts.filter((account) => account.entered > 0);
  if (filled.length === 0) return leg.pnl ?? (leg.final ? leg.booked_pnl : null);
  let total = 0;
  for (const account of filled) {
    const value = accountPnl(leg, account);
    if (value === null) return null;
    total += value;
  }
  return round(total, leg.currency);
}

export function legMoney(leg: LegRow): { open: number | null; booked: number } {
  if (nothingFilled(leg)) return { open: 0, booked: 0 };
  const filled = leg.accounts.filter((account) => account.entered > 0);
  if (filled.length === 0) return { open: leg.final ? 0 : leg.open_pnl, booked: leg.booked_pnl ?? 0 };
  let open: number | null = 0;
  let booked = 0;
  for (const account of filled) {
    booked += accountBooked(leg, account);
    const value = accountOpen(leg, account);
    open = open === null || value === null ? null : open + value;
  }
  return { open: open === null ? null : round(open, leg.currency), booked: round(booked, leg.currency) };
}

export function accountEntryAt(leg: LegRow, account: LegRowAccount): string | null {
  if (account.entry_at !== undefined) return account.entry_at;
  return account.entered > 0 ? leg.entry_at : null;
}

export function accountExitAt(leg: LegRow, account: LegRowAccount): string | null {
  if (account.exit_at !== undefined) return account.exit_at;
  return account.exited > 0 && heldLots(account) === 0 ? leg.exit_at : null;
}

export function holdsOn(leg: LegRow, accountId: number): boolean {
  return leg.accounts.some((account) => account.account_id === accountId);
}

export function legForAccount(leg: LegRow, accountId: number): LegRow {
  const account = leg.accounts.find((item) => item.account_id === accountId);
  if (!account) return leg;
  return { ...leg, accounts: [account], fill_pnl: accountPnl(leg, account) };
}

export function openOn(leg: LegRow, accountId: number): boolean {
  const account = leg.accounts.find((item) => item.account_id === accountId);
  return Boolean(account && !leg.final && (heldLots(account) > 0 || account.status === "entering"));
}

export function shortInstrument(leg: Pick<LegRow, "display" | "symbol">): string {
  const words = (leg.display || leg.symbol).split(/\s+/);
  const last = words[words.length - 1];
  if ((last === "CE" || last === "PE") && words.length >= 2) return words.slice(-2).join(" ");
  if (last === "FUT" && words.length >= 2) return `${words[0]} FUT`;
  return leg.display || leg.symbol;
}
