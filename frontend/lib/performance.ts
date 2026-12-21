import { formatCompactMoney } from "./monitor";

export type Tone = "pos" | "neg" | "neutral";

export const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function isNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

export function toneFor(value: number | null | undefined): Tone {
  if (!isNumber(value) || value === 0) return "neutral";
  return value > 0 ? "pos" : "neg";
}

function digitsFor(currency: string, value: number): number {
  if (currency !== "USD") return 2;
  const size = Math.abs(value);
  if (size === 0 || size >= 1) return 2;
  if (size >= 0.01) return 4;
  return 6;
}

export function money(value: number | null | undefined, currency: string): string {
  if (!isNumber(value)) return "—";
  const usd = currency === "USD";
  const digits = digitsFor(currency, value);
  const text = Math.abs(value).toLocaleString(usd ? "en-US" : "en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: digits,
  });
  const sign = value < 0 && Math.abs(value) >= 10 ** -digits / 2 ? "−" : "";
  return `${sign}${usd ? "$" : "₹"}${text}`;
}

export function exact(value: number | null | undefined, currency: string): string {
  if (!isNumber(value)) return "—";
  const usd = currency === "USD";
  const text = Math.abs(value).toLocaleString(usd ? "en-US" : "en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: usd ? 8 : 2,
  });
  return `${value < 0 ? "−" : ""}${usd ? "$" : "₹"}${text}`;
}

export function compactMoney(value: number | null | undefined, currency: string): string {
  if (!isNumber(value)) return "—";
  if (Math.abs(value) < 1000) return money(value, currency);
  return formatCompactMoney(value, currency, false);
}

export function pct(value: number | null | undefined, digits = 1): string {
  if (!isNumber(value)) return "—";
  return `${num(value, digits)}%`;
}

export function num(value: number | null | undefined, digits = 2): string {
  if (!isNumber(value)) return "—";
  return value.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits }).replace(/^-/, "−");
}

export function plural(value: number | null | undefined, one: string, many = `${one}s`): string {
  return `${count(value)} ${value === 1 ? one : many}`;
}

export function count(value: number | null | undefined): string {
  return isNumber(value) ? Math.round(value).toLocaleString("en-IN") : "—";
}

const dayFormat = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const shortDayFormat = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
const monthFormat = new Intl.DateTimeFormat("en-GB", { month: "short", year: "2-digit", timeZone: "UTC" });

function utcDay(value: string): Date {
  return new Date(`${value.slice(0, 10)}T00:00:00Z`);
}

export function day(value: string | null | undefined): string {
  return value ? dayFormat.format(utcDay(value)) : "—";
}

export function tradeDay(value: string | null | undefined): string {
  if (!value) return "—";
  return value.slice(0, 4) === String(new Date().getFullYear()) ? shortDayFormat.format(utcDay(value)) : day(value);
}

export function shortDay(value: string): string {
  return shortDayFormat.format(utcDay(value));
}

export function monthLabel(value: string): string {
  return monthFormat.format(utcDay(value));
}

export function shiftMonths(dayText: string, months: number): string {
  const date = utcDay(dayText);
  const dayOfMonth = date.getUTCDate();
  date.setUTCDate(1);
  date.setUTCMonth(date.getUTCMonth() - months);
  const last = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + 1, 0)).getUTCDate();
  date.setUTCDate(Math.min(dayOfMonth, last));
  return date.toISOString().slice(0, 10);
}

export function niceStep(span: number, count: number): number {
  const raw = span / Math.max(1, count);
  if (!(raw > 0)) return 1;
  const power = 10 ** Math.floor(Math.log10(raw));
  const unit = raw / power;
  return (unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 2.5 ? 2.5 : unit <= 5 ? 5 : 10) * power;
}

export function scale(values: number[], count: number, includeZero = true) {
  let lo = Math.min(...values, ...(includeZero ? [0] : []));
  let hi = Math.max(...values, ...(includeZero ? [0] : []));
  if (hi - lo < 1e-12) {
    const spread = Math.max(Math.abs(hi) * 0.1, 1e-6);
    hi += spread;
    lo -= spread;
  }
  const step = niceStep(hi - lo, count);
  lo = Math.floor(lo / step + 1e-9) * step;
  hi = Math.ceil(hi / step - 1e-9) * step;
  const ticks: number[] = [];
  for (let tick = lo; tick <= hi + step / 2; tick += step) ticks.push(Math.abs(tick) < step / 1e6 ? 0 : tick);
  return { lo, hi, ticks };
}
