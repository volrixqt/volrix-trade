import { formatSegmentPrice } from "./format";

export type SentOrder = {
  order_type: string;
  price: string | null;
  protection?: string | null;
};

export function sentAs(sent: SentOrder, segment: string | null | undefined): string | null {
  if (!sent.protection) return null;
  const band = `${sent.protection}%`;
  const price = formatSegmentPrice(sent.price, segment);
  if (sent.order_type === "MARKET") return `Market (protected ${band})`;
  if (sent.order_type === "SL_M") return `SL-market (protected ${band})`;
  if (sent.order_type === "LIMIT") return `Limit ${price} (aggressive, from market)`;
  if (sent.order_type === "SL") return `Stop-loss ${price} (${band} past the trigger, from SL-market)`;
  return null;
}

export function parentSentAs(order: {
  order_type: string;
  sent_order_type?: string | null;
  sent_price?: string | null;
  protection?: string | null;
  segment: string;
}): string | null {
  return sentAs(
    { order_type: order.sent_order_type ?? order.order_type, price: order.sent_price ?? null, protection: order.protection },
    order.segment,
  );
}
