"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent } from "react";

import {
  ApiError,
  api,
  type Account,
  type Instrument,
  type InstrumentSearch,
  type Order,
  type OrderProduct,
  type OrderSide,
  type OrderType,
  type OrderValidity,
  type PlaceOrder,
} from "@/lib/api";
import { formatCount, formatDate, formatSegmentPrice, priceCurrency } from "@/lib/format";
import { useApi } from "@/lib/use-api";

import { BrokerMark } from "./broker-mark";
import { FormAlert } from "./form-alert";
import { TextField } from "./text-field";
import { Button, Card, Notice, Skeleton, Switch } from "./ui";

const SIDES: { value: OrderSide; label: string }[] = [
  { value: "BUY", label: "Buy" },
  { value: "SELL", label: "Sell" },
];

const ORDER_TYPES: { value: OrderType; label: string }[] = [
  { value: "MARKET", label: "Market" },
  { value: "LIMIT", label: "Limit" },
  { value: "SL", label: "Stop-loss" },
  { value: "SL_M", label: "SL-market" },
];

const PRODUCTS: { value: OrderProduct; label: string }[] = [
  { value: "INTRADAY", label: "Intraday" },
  { value: "DELIVERY", label: "Delivery" },
  { value: "CARRYFORWARD", label: "Carry forward" },
  { value: "MTF", label: "MTF (margin trading)" },
];

const VALIDITIES: { value: OrderValidity; label: string }[] = [
  { value: "DAY", label: "Day" },
  { value: "IOC", label: "Immediate or cancel" },
];

type Props = {
  accounts: Account[] | undefined;
  accountsError?: string;
  onPlaced: (order: Order) => void;
  onClose: () => void;
};

export function ChoiceGroup<T extends string>({
  label,
  options,
  value,
  onChange,
  error,
  id,
}: {
  label: string;
  options: { value: T; label: string }[];
  value: T | null;
  onChange: (value: T) => void;
  error?: string;
  id: string;
}) {
  return (
    <div className="field">
      <span className="field-label" id={`${id}-label`}>
        {label}
      </span>
      <div
        className="choice-grid choice-grid-compact"
        role="radiogroup"
        aria-labelledby={`${id}-label`}
        aria-describedby={error ? `${id}-error` : undefined}
        aria-invalid={error ? true : undefined}
      >
        {options.map((option) => (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={option.value === value}
            className={`choice choice-${option.value.toLowerCase()}`}
            onClick={() => onChange(option.value)}
          >
            {option.label}
          </button>
        ))}
      </div>
      {error && (
        <p id={`${id}-error`} className="field-error">
          {error}
        </p>
      )}
    </div>
  );
}

function newIntentId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(12));
  return `m${Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("")}`;
}

function isPositiveInteger(value: string): boolean {
  return /^\d+$/.test(value.trim()) && Number(value) > 0;
}

export function PlaceOrderForm({ accounts, accountsError, onPlaced, onClose }: Props) {
  const active = accounts?.filter((account) => account.session.status === "active") ?? [];
  const [accountChoice, setAccountChoice] = useState<number | null>(null);
  const account = active.find((item) => item.id === accountChoice) ?? (active.length === 1 ? active[0] : undefined);

  const [query, setQuery] = useState("");
  const [debounced, setDebounced] = useState("");
  const [instrument, setInstrument] = useState<Instrument | null>(null);
  const [side, setSide] = useState<OrderSide | null>(null);
  const [quantity, setQuantity] = useState("1");
  const [orderType, setOrderType] = useState<OrderType>("LIMIT");
  const [product, setProduct] = useState<OrderProduct>("INTRADAY");
  const [validity, setValidity] = useState<OrderValidity>("DAY");
  const [price, setPrice] = useState("");
  const [trigger, setTrigger] = useState("");
  const [afterMarket, setAfterMarket] = useState(false);
  const [maxChild, setMaxChild] = useState("");
  const [confirmedQuantity, setConfirmedQuantity] = useState<string | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const unanswered = useRef<{ order: string; intentId: string } | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(query.trim()), 250);
    return () => clearTimeout(timer);
  }, [query]);

  const searchSegment = account?.broker === "delta" ? "&segment=DELTA_FO" : "";
  const searchPath =
    debounced && !instrument ? `/instruments/search?q=${encodeURIComponent(debounced)}&limit=20${searchSegment}` : null;
  const search = useApi<InstrumentSearch>(searchPath);

  const unit: Order["quantity_unit"] = instrument?.segment.endsWith("_EQ") ? "shares" : "lots";
  const unitSingular = unit === "lots" ? "lot" : "share";
  const mapped = instrument && account ? (instrument.brokers[account.broker] ?? null) : null;
  const contracts = instrument?.segment === "DELTA_FO";
  const currency = priceCurrency(instrument?.segment);
  const showPrice = (value: string) => formatSegmentPrice(value, instrument?.segment);
  const needsPrice = orderType === "LIMIT" || orderType === "SL";
  const needsTrigger = orderType === "SL" || orderType === "SL_M";
  const quantityNumber = isPositiveInteger(quantity) ? Number(quantity) : null;
  const lotSize = instrument && unit === "lots" ? instrument.lot_size : 1;
  const lotDoubt = quantityNumber !== null && lotSize > 1 && quantityNumber % lotSize === 0;
  const doubtKey = lotDoubt ? `${instrument?.key}:${quantityNumber}` : null;
  const lotsConfirmed = doubtKey !== null && confirmedQuantity === doubtKey;

  function validate(): Record<string, string> {
    const found: Record<string, string> = {};
    if (!account) found.account_id = "Choose the account to trade on.";
    if (!instrument) found.instrument = "Search for an instrument and pick it from the list.";
    if (!side) found.side = "Choose buy or sell.";
    if (!isPositiveInteger(quantity)) found.quantity = `Enter a whole number of ${unit}, 1 or more.`;
    if (needsPrice && !(Number(price) > 0)) found.price = "Enter the limit price.";
    if (needsTrigger && !(Number(trigger) > 0)) found.trigger_price = "Enter the trigger price.";
    if (maxChild.trim() && !isPositiveInteger(maxChild)) {
      found.max_child_qty = `Enter a whole number of ${unit}, or leave it empty.`;
    }
    if (lotDoubt && !lotsConfirmed && quantityNumber !== null) {
      found.quantity = `Quantity is in lots: ${formatCount(quantityNumber)} lots is ${formatCount(
        quantityNumber * lotSize,
      )} units. Enter ${formatCount(quantityNumber / lotSize)} for ${formatCount(quantityNumber)} units, or confirm below.`;
    }
    return found;
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    const found = validate();
    setErrors(found);
    if (Object.keys(found).length > 0 || !account || !instrument || !side) return;

    const body: PlaceOrder = {
      account_id: account.id,
      instrument: instrument.key,
      side,
      quantity: Number(quantity),
      order_type: orderType,
      product,
      validity,
      price: needsPrice ? price.trim() : null,
      trigger_price: needsTrigger ? trigger.trim() : null,
      after_market: afterMarket,
      max_child_qty: maxChild.trim() ? Number(maxChild) : null,
      ...(lotsConfirmed ? { confirm_quantity: true } : {}),
    };
    setBusy(true);
    const same = JSON.stringify(body);
    const intentId = unanswered.current?.order === same ? unanswered.current.intentId : newIntentId();
    unanswered.current = { order: same, intentId };
    try {
      const order = await api<Order>("/orders", { body: { ...body, intent_id: intentId } });
      unanswered.current = null;
      onPlaced(order);
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      const answered = apiError !== null && apiError.status > 0 && apiError.data !== null;
      if (answered) unanswered.current = null;
      setErrors(apiError?.fields ?? {});
      setFailure(apiError?.message ?? "Something went wrong. Try again.");
    } finally {
      setBusy(false);
    }
  }

  function chooseInstrument(item: Instrument) {
    setInstrument(item);
    setErrors((current) => {
      const next = { ...current };
      delete next.instrument;
      return next;
    });
    if (item.segment.endsWith("_EQ") && product === "CARRYFORWARD") setProduct("DELIVERY");
    if (!item.segment.endsWith("_EQ") && (product === "DELIVERY" || product === "MTF")) setProduct("CARRYFORWARD");
    if (item.segment === "DELTA_FO") setProduct("CARRYFORWARD");
  }

  const closeButton = (
    <Button size="sm" variant="ghost" onClick={onClose} disabled={busy}>
      Close
    </Button>
  );

  if (!accounts) {
    return (
      <Card title="Place order" actions={closeButton}>
        {accountsError ? <Notice tone="danger">{accountsError}</Notice> : <Skeleton lines={3} />}
      </Card>
    );
  }

  if (active.length === 0) {
    return (
      <Card title="Place order" actions={closeButton}>
        <p className="muted">
          No broker account is logged in right now. Log in to one on the{" "}
          <Link href="/connections/brokers">Brokers</Link> page, then place the order here.
        </p>
      </Card>
    );
  }

  const shownErrors = new Set([
    "account_id",
    "instrument",
    "side",
    "quantity",
    "order_type",
    "product",
    "validity",
    "price",
    "trigger_price",
    "after_market",
    "max_child_qty",
  ]);
  const otherErrors = Object.entries(errors).filter(([key]) => !shownErrors.has(key));

  return (
    <Card
      title="Place order"
      description="Send a manual order to one of your logged-in broker accounts."
      actions={closeButton}
    >
      <form className="form form-wide place-order" onSubmit={submit} noValidate>
        {failure && (
          <FormAlert>
            {failure}
            {otherErrors.map(([key, message]) => (
              <span key={key} className="form-alert-line">
                {message}
              </span>
            ))}
          </FormAlert>
        )}

        <fieldset className="form-section order-account-fields">
          <legend>Account</legend>
          <div
            className="choice-grid"
            role="radiogroup"
            aria-label="Account"
            aria-describedby={errors.account_id ? "order-account-error" : undefined}
          >
            {active.map((item) => (
              <button
                key={item.id}
                type="button"
                role="radio"
                aria-checked={item.id === account?.id}
                className="choice"
                onClick={() => setAccountChoice(item.id)}
              >
                <BrokerMark broker={item.broker} />
                <span className="choice-text">
                  {item.label}
                  <span className="cell-meta">{item.broker_name}</span>
                </span>
              </button>
            ))}
          </div>
          {errors.account_id && (
            <p id="order-account-error" className="field-error">
              {errors.account_id}
            </p>
          )}
          {accounts.length > active.length && (
            <p className="field-hint">Only accounts that are logged in right now are listed.</p>
          )}
        </fieldset>

        <fieldset className="form-section order-instrument-fields">
          <legend>Instrument</legend>
          {instrument ? (
            <div className="picked-instrument">
              <div className="picked-instrument-head">
                <div>
                  <p className="cell-title">{instrument.display_name}</p>
                  <p className="cell-meta mono">
                    {instrument.key}
                    {account && (
                      <>
                        {" · "}
                        {account.broker_name}: {mapped ? mapped.symbol : "not listed"}
                      </>
                    )}
                  </p>
                  <p className="cell-meta">
                    {contracts
                      ? instrument.contract?.contract_value
                        ? `Quantity in contracts · 1 contract = ${instrument.contract.contract_value} ${instrument.contract.contract_unit ?? ""}`.trimEnd()
                        : "Quantity in contracts"
                      : unit === "lots"
                        ? `1 lot = ${formatCount(instrument.lot_size)} units`
                        : "Quantity in shares"}
                    {instrument.tick_size && <> · tick {showPrice(instrument.tick_size)}</>}
                    {instrument.expiry && <> · expires {formatDate(instrument.expiry)}</>}
                  </p>
                </div>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setInstrument(null);
                  }}
                >
                  Change
                </Button>
              </div>
              {!instrument.tradable && (
                <Notice tone="danger">This instrument can&apos;t be traded (indices aren&apos;t orderable).</Notice>
              )}
              {instrument.tradable && account && !mapped && (
                <Notice tone="warning">
                  {account.broker_name} doesn&apos;t list this instrument in today&apos;s file, so the order can&apos;t
                  be placed on {account.label}.
                </Notice>
              )}
              {instrument.tradable && mapped && mapped.qty_multiplier === null && (
                <Notice tone="warning">
                  The quantity unit for this instrument at {account?.broker_name} isn&apos;t verified, so Volrix will
                  block the order.
                </Notice>
              )}
              {errors.instrument && <p className="field-error">{errors.instrument}</p>}
            </div>
          ) : (
            <div className="field search-field">
              <label htmlFor="order-instrument">Search</label>
              <input
                id="order-instrument"
                type="search"
                placeholder="NIFTY 23 NOV 20050 CE, SBIN, NATGASMINI FUT…"
                autoComplete="off"
                spellCheck={false}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                aria-invalid={errors.instrument ? true : undefined}
                aria-describedby={errors.instrument ? "order-instrument-error" : undefined}
              />
              {errors.instrument && (
                <p id="order-instrument-error" className="field-error">
                  {errors.instrument}
                </p>
              )}
            </div>
          )}

          {!instrument && searchPath && (
            <>
              {search.error && <Notice tone="danger">{search.error.message}</Notice>}
              {search.loading && !search.data && <Skeleton lines={3} />}
              {search.data && search.data.results.length === 0 && (
                <p className="muted">Nothing matches “{debounced}”.</p>
              )}
              {search.data && search.data.results.length > 0 && (
                <ul className="picker-results" aria-label="Matching instruments">
                  {search.data.results.map((item) => {
                    const symbol = account ? item.brokers[account.broker] : undefined;
                    return (
                      <li key={item.key}>
                        <button
                          type="button"
                          className="picker-option"
                          onClick={() => chooseInstrument(item)}
                          disabled={!item.tradable}
                        >
                          <span>
                            <span className="cell-title">{item.display_name}</span>
                            <span className="cell-meta mono">{item.key}</span>
                          </span>
                          <span className="picker-option-side">
                            {!item.tradable ? (
                              <span className="muted">Not tradable</span>
                            ) : account ? (
                              symbol ? (
                                <span className="mono">{symbol.symbol}</span>
                              ) : (
                                <span className="text-warning">Not at {account.broker_name}</span>
                              )
                            ) : null}
                          </span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </>
          )}
        </fieldset>

        <fieldset className="form-section">
          <legend>Order</legend>
          <ChoiceGroup
            id="order-side"
            label="Side"
            options={SIDES}
            value={side}
            onChange={setSide}
            error={errors.side}
          />
          <div className="field-pair">
            <TextField
              id="order-quantity"
              label={`Quantity (${unit})`}
              inputMode="numeric"
              autoComplete="off"
              value={quantity}
              onChange={(event) => setQuantity(event.target.value)}
              error={errors.quantity}
              hint={
                contracts
                  ? "Number of contracts."
                  : instrument && unit === "lots"
                    ? `1 lot = ${formatCount(instrument.lot_size)} units${
                        quantityNumber ? ` · ${formatCount(quantityNumber * instrument.lot_size)} units in total` : ""
                      }`
                    : instrument
                      ? "Number of shares."
                      : undefined
              }
            />
            <div className="field">
              <label htmlFor="order-product">Product</label>
              <select
                id="order-product"
                value={product}
                onChange={(event) => setProduct(event.target.value as OrderProduct)}
                aria-invalid={errors.product ? true : undefined}
                aria-describedby="order-product-hint"
              >
                {PRODUCTS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
              {errors.product ? (
                <p className="field-error" id="order-product-hint">
                  {errors.product}
                </p>
              ) : (
                <p className="field-hint" id="order-product-hint">
                  Delivery and MTF are for cash; carry forward is for F&amp;O and MCX. Intraday closes the same day.
                </p>
              )}
            </div>
          </div>
          <ChoiceGroup
            id="order-type"
            label="Order type"
            options={ORDER_TYPES}
            value={orderType}
            onChange={setOrderType}
            error={errors.order_type}
          />
          {(needsPrice || needsTrigger) && (
            <div className="field-pair">
              {needsPrice && (
                <TextField
                  id="order-price"
                  label={`Limit price (${currency})`}
                  inputMode="decimal"
                  autoComplete="off"
                  value={price}
                  onChange={(event) => setPrice(event.target.value)}
                  error={errors.price}
                  hint={instrument?.tick_size ? `Multiple of ${showPrice(instrument.tick_size)}.` : undefined}
                />
              )}
              {needsTrigger && (
                <TextField
                  id="order-trigger"
                  label={`Trigger price (${currency})`}
                  inputMode="decimal"
                  autoComplete="off"
                  value={trigger}
                  onChange={(event) => setTrigger(event.target.value)}
                  error={errors.trigger_price}
                  hint="The order goes to the exchange once the price reaches this."
                />
              )}
            </div>
          )}
          <ChoiceGroup
            id="order-validity"
            label="Validity"
            options={VALIDITIES}
            value={validity}
            onChange={setValidity}
            error={errors.validity}
          />
          <Switch
            id="order-amo"
            checked={afterMarket}
            onChange={setAfterMarket}
            label="After-market order (AMO)"
            description={
              errors.after_market ??
              "Queue it with the broker while the market is closed; it goes out at the next open."
            }
          />
          <details className="advanced" open={Boolean(errors.max_child_qty) || undefined}>
            <summary>Advanced</summary>
            <TextField
              id="order-max-child"
              label={`Max ${unit} per child order`}
              inputMode="numeric"
              autoComplete="off"
              placeholder="No limit"
              value={maxChild}
              onChange={(event) => setMaxChild(event.target.value)}
              error={errors.max_child_qty}
              hint={`Volrix splits a larger order into child orders of at most this many ${unit}. Leave empty to only split at the exchange's freeze limit.`}
            />
          </details>
        </fieldset>

        <div className="place-order-footer">
          <Notice tone="warning" title="This is a real order">
            Volrix sends it straight to {account ? account.broker_name : "your broker"}. If it fills, the position and
            the money are real.
          </Notice>
          {instrument && lotDoubt && quantityNumber !== null && doubtKey !== null && (
            <Notice
              tone="danger"
              title={`${formatCount(quantityNumber)} lots is ${formatCount(quantityNumber * lotSize)} units`}
            >
              <p>
                Quantity is in lots, and one lot of {instrument.display_name} is {formatCount(lotSize)} units. For one
                lot enter 1; for {formatCount(quantityNumber)} units enter {formatCount(quantityNumber / lotSize)}.
              </p>
              <label className="confirm-option">
                <input
                  type="checkbox"
                  checked={lotsConfirmed}
                  onChange={(event) => setConfirmedQuantity(event.target.checked ? doubtKey : null)}
                />
                <span>
                  Yes, place {formatCount(quantityNumber)} lots ({formatCount(quantityNumber * lotSize)} units)
                </span>
              </label>
            </Notice>
          )}
          {account && instrument && side && quantityNumber && (
            <p className="order-summary">
              <strong>
                {side === "BUY" ? "Buy" : "Sell"} {formatCount(quantityNumber)}{" "}
                {quantityNumber === 1 ? unitSingular : unit}
              </strong>{" "}
              of <strong>{instrument.display_name}</strong>
              {orderType === "MARKET" && " at market"}
              {needsPrice && price && <> at {showPrice(price)}</>}
              {needsTrigger && trigger && <>, trigger {showPrice(trigger)}</>},{" "}
              {PRODUCTS.find((item) => item.value === product)?.label.toLowerCase()}
              {validity === "IOC" && ", IOC"}
              {afterMarket && ", after-market"} on {account.label}.
            </p>
          )}
          <div className="form-actions form-actions-start">
            <Button variant="primary" type="submit" busy={busy} busyLabel="Placing…">
              {side === "SELL" ? "Place sell order" : side === "BUY" ? "Place buy order" : "Place order"}
            </Button>
            <Button variant="ghost" onClick={onClose} disabled={busy}>
              Cancel
            </Button>
          </div>
        </div>
      </form>
    </Card>
  );
}
