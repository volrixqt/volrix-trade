import type { Money, MoneyByCurrency } from "./api";
import type { Currency } from "./format";

export type DeltaView = { inr: boolean; rate: number };

export const NATIVE_VIEW: DeltaView = { inr: false, rate: 1 };

export function shownPnl(
  value: number | null | undefined,
  currency: Currency,
  view: DeltaView,
): { value: number | null | undefined; currency: Currency; converted: boolean } {
  if (view.inr && currency === "USD" && value !== null && value !== undefined && Number.isFinite(value)) {
    return { value: value * view.rate, currency: "INR", converted: true };
  }
  return { value, currency, converted: false };
}

export function shownCurrency(currency: Currency, view: DeltaView): Currency {
  return view.inr && currency === "USD" ? "INR" : currency;
}

export function mergedMoney(money: MoneyByCurrency, view: DeltaView): MoneyByCurrency {
  const usd = money.USD;
  if (!view.inr || !usd) return money;
  const inr: Money = money.INR ?? { open: 0, booked: 0, total: 0, stale: false };
  return {
    INR: {
      open: inr.open + usd.open * view.rate,
      booked: inr.booked + usd.booked * view.rate,
      total: inr.total + usd.total * view.rate,
      stale: inr.stale || usd.stale,
    },
  };
}
