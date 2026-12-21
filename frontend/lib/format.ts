const dateTime = new Intl.DateTimeFormat("en-IN", {
  day: "numeric",
  month: "short",
  hour: "numeric",
  minute: "2-digit",
});

export function formatDateTime(value: string | null | undefined): string {
  return value ? dateTime.format(new Date(value)) : "—";
}

export function formatRupees(value: string | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `₹${Number(value).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

const USD_SEGMENTS = new Set(["DELTA_FO"]);

export function priceCurrency(segment: string | null | undefined): "USD" | "₹" {
  return segment && USD_SEGMENTS.has(segment) ? "USD" : "₹";
}

export function formatSegmentPrice(value: string | null | undefined, segment: string | null | undefined): string {
  if (priceCurrency(segment) === "₹") return formatRupees(value);
  if (value === null || value === undefined) return "—";
  return `$${Number(value).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 8 })}`;
}

export function formatMoney(value: string | null | undefined, currency: string): string {
  if (value === null || value === undefined) return "—";
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  const sign = number < 0 ? "−" : "";
  const digits = Math.abs(number).toLocaleString(currency === "INR" ? "en-IN" : "en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: currency === "INR" || currency === "USD" ? 2 : 8,
  });
  if (currency === "INR") return `${sign}₹${digits}`;
  if (currency === "USD") return `${sign}$${digits}`;
  return `${sign}${digits} ${currency}`;
}

const shortDate = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });

export function formatDate(value: string | null | undefined): string {
  return value ? shortDate.format(new Date(`${value}T00:00:00Z`)) : "—";
}

export function formatCount(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : value.toLocaleString("en-IN");
}

export function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(0)} KB`;
  if (value < 1024 * 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  return `${(value / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

const IST = "Asia/Kolkata";
const istTime = new Intl.DateTimeFormat("en-IN", {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
  timeZone: IST,
});
const istDay = new Intl.DateTimeFormat("en-CA", { timeZone: IST });

export function formatTime(value: string | null | undefined): string {
  return value ? istTime.format(new Date(value)) : "—";
}

export function todayIst(): string {
  return istDay.format(new Date());
}

const istClock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: IST });
const istWeekdayDate = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: IST });
const istFull = new Intl.DateTimeFormat("en-GB", {
  weekday: "short",
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
  timeZone: IST,
});

function shiftDay(day: string, offset: number): string {
  return new Date(Date.parse(`${day}T00:00:00Z`) + offset * 86_400_000).toISOString().slice(0, 10);
}

export function formatIstMoment(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  const day = istDay.format(date);
  const today = todayIst();
  const clock = istClock.format(date);
  if (day === today) return `Today ${clock}`;
  if (day === shiftDay(today, 1)) return `Tomorrow ${clock}`;
  if (day === shiftDay(today, -1)) return `Yesterday ${clock}`;
  return `${istWeekdayDate.format(date)}, ${clock}`;
}

export function formatIstFull(value: string | null | undefined): string {
  return value ? `${istFull.format(new Date(value))} IST` : "—";
}

export function formatAgo(value: string | null | undefined): string {
  if (!value) return "—";
  const seconds = Math.round((Date.now() - Date.parse(value)) / 1000);
  if (seconds < 45) return "Just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  return formatIstMoment(value);
}

const twoDecimals: Intl.NumberFormatOptions = { minimumFractionDigits: 2, maximumFractionDigits: 2 };

export function formatPrice(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return value.toLocaleString("en-IN", twoDecimals);
}

export function formatInr(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return `${value < 0 ? "−" : ""}₹${Math.abs(value).toLocaleString("en-IN", twoDecimals)}`;
}

export function formatPnl(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  return `${sign}₹${Math.abs(value).toLocaleString("en-IN", twoDecimals)}`;
}

export function pnlClass(value: number | null | undefined): string {
  if (value === null || value === undefined || value === 0) return "pnl";
  return value > 0 ? "pnl pnl-up" : "pnl pnl-down";
}

export function msToIso(value: number | null | undefined): string | null {
  return value === null || value === undefined ? null : new Date(value).toISOString();
}

export type Currency = "INR" | "USD";

const usdDecimals: Intl.NumberFormatOptions = { minimumFractionDigits: 2, maximumFractionDigits: 4 };

export function formatAmountIn(value: number | null | undefined, currency: Currency = "INR"): string {
  if (currency !== "USD") return formatInr(value);
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return `${value < 0 ? "−" : ""}$${Math.abs(value).toLocaleString("en-US", usdDecimals)}`;
}

export function formatPnlIn(value: number | null | undefined, currency: Currency = "INR"): string {
  if (currency !== "USD") return formatPnl(value);
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  return `${sign}$${Math.abs(value).toLocaleString("en-US", usdDecimals)}`;
}

export function currencySign(currency: Currency = "INR"): string {
  return currency === "USD" ? "$" : "₹";
}

export function formatCoins(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return value.toLocaleString("en-US", { maximumFractionDigits: 6 });
}

const istClockSeconds = new Intl.DateTimeFormat("en-GB", {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
  timeZone: IST,
});
const istFullMs = new Intl.DateTimeFormat("en-GB", {
  weekday: "short",
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  fractionalSecondDigits: 3,
  hourCycle: "h23",
  timeZone: IST,
});

function toDate(value: string | number | null | undefined): Date | null {
  if (value === null || value === undefined || value === "") return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function formatClock(value: string | number | null | undefined): string {
  const date = toDate(value);
  if (!date) return "—";
  return `${istClockSeconds.format(date)}.${String(date.getUTCMilliseconds()).padStart(3, "0")}`;
}

export function formatBrokerClock(value: string | number | null | undefined): string {
  const date = toDate(value);
  if (!date) return "—";
  return date.getUTCMilliseconds() === 0 ? istClockSeconds.format(date) : formatClock(date.getTime());
}

export function formatClockFull(value: string | number | null | undefined): string {
  const date = toDate(value);
  return date ? `${istFullMs.format(date)} IST` : "—";
}

export function formatClockSeconds(value: string | number | null | undefined): string {
  const date = toDate(value);
  return date ? istClockSeconds.format(date) : "—";
}

export function isTodayIst(value: string | number | null | undefined): boolean {
  const date = toDate(value);
  return date !== null && istDay.format(date) === todayIst();
}
