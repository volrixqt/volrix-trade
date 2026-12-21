"use client";

import { useState, type FormEvent } from "react";

import { ApiError, api, type ModifyOrder, type Order } from "@/lib/api";
import { formatRupees } from "@/lib/format";

import { FormAlert } from "./form-alert";
import { ChoiceGroup } from "./place-order";
import { TextField } from "./text-field";
import { Button } from "./ui";

type ModifiableType = ModifyOrder["order_type"];

const ORDER_TYPES: { value: ModifiableType; label: string }[] = [
  { value: "LIMIT", label: "Limit" },
  { value: "SL", label: "Stop-loss" },
  { value: "SL_M", label: "SL-market" },
];

type Props = { order: Order; onModified: (order: Order) => void; onClose: () => void };

export function ModifyOrderForm({ order, onModified, onClose }: Props) {
  const [orderType, setOrderType] = useState<ModifiableType>(
    order.order_type === "MARKET" ? "LIMIT" : order.order_type,
  );
  const [price, setPrice] = useState(order.price ?? "");
  const [trigger, setTrigger] = useState(order.trigger_price ?? "");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const needsPrice = orderType === "LIMIT" || orderType === "SL";
  const needsTrigger = orderType === "SL" || orderType === "SL_M";
  const id = `modify-${order.intent_id}`;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    const found: Record<string, string> = {};
    if (needsPrice && !(Number(price) > 0)) found.price = "Enter the new limit price.";
    if (needsTrigger && !(Number(trigger) > 0)) found.trigger_price = "Enter the new trigger price.";
    setErrors(found);
    if (Object.keys(found).length > 0) return;

    const body: ModifyOrder = {
      order_type: orderType,
      price: needsPrice ? price.trim() : null,
      trigger_price: needsTrigger ? trigger.trim() : null,
    };
    setBusy(true);
    try {
      const updated = await api<Order>(`/orders/${encodeURIComponent(order.intent_id)}/modify`, { body });
      onModified(updated);
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      setErrors(apiError?.fields ?? {});
      setFailure(apiError?.message ?? "Something went wrong. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="form modify-order" onSubmit={submit} noValidate aria-label="Modify order">
      <div>
        <h3 className="detail-heading">Modify order</h3>
        <p className="field-hint">
          Now {order.order_type === "SL_M" ? "SL-market" : order.order_type.toLowerCase()}
          {order.price && <> at {formatRupees(order.price)}</>}
          {order.trigger_price && <>, trigger {formatRupees(order.trigger_price)}</>}. Every open child order is
          modified at the broker. To change quantity, cancel and place a new order.
        </p>
      </div>
      {failure && (
        <FormAlert>
          {failure}
          {errors.quantity && <span className="form-alert-line">{errors.quantity}</span>}
        </FormAlert>
      )}
      <ChoiceGroup
        id={`${id}-type`}
        label="Order type"
        options={ORDER_TYPES}
        value={orderType}
        onChange={setOrderType}
        error={errors.order_type}
      />
      <div className="field-pair">
        {needsPrice && (
          <TextField
            id={`${id}-price`}
            label="Limit price (₹)"
            inputMode="decimal"
            autoComplete="off"
            value={price}
            onChange={(event) => setPrice(event.target.value)}
            error={errors.price}
          />
        )}
        {needsTrigger && (
          <TextField
            id={`${id}-trigger`}
            label="Trigger price (₹)"
            inputMode="decimal"
            autoComplete="off"
            value={trigger}
            onChange={(event) => setTrigger(event.target.value)}
            error={errors.trigger_price}
          />
        )}
      </div>
      <div className="form-actions form-actions-start">
        <Button variant="primary" size="sm" type="submit" busy={busy} busyLabel="Sending…">
          Send modification
        </Button>
        <Button variant="ghost" size="sm" onClick={onClose} disabled={busy}>
          Close
        </Button>
      </div>
    </form>
  );
}
