"use client";

import { useState, type FormEvent } from "react";

import { ApiError, api, type Account, type TestOrder, type TestOrderPreview } from "@/lib/api";
import { formatRupees } from "@/lib/format";
import { useApi } from "@/lib/use-api";

import { Button, StatusPill, type Tone } from "./ui";

const STATE: Record<TestOrder["state"], { tone: Tone; label: string }> = {
  pending: { tone: "info", label: "Pending" },
  filled: { tone: "warning", label: "Filled" },
  cancelled: { tone: "success", label: "Cancelled" },
  rejected: { tone: "danger", label: "Rejected" },
  unknown: { tone: "neutral", label: "Unknown" },
};

type Props = { account: Account; defaultSymbol: string; onSessionLost: () => void };

export function TestOrderPanel({ account, defaultSymbol, onSessionLost }: Props) {
  const [open, setOpen] = useState(false);
  const active = account.session.status === "active";
  const pending = useApi<TestOrder[]>(active ? `/accounts/${account.id}/test-orders` : null);
  const leftOpen = pending.data?.find((order) => order.state === "pending");
  const expanded = open || !!leftOpen;

  return (
    <section className="connect-section to" aria-labelledby="to-title">
      <div className="connect-head">
        <h3 id="to-title" className="connect-title">
          Check orders work
        </h3>
        {!expanded && (
          <Button size="sm" variant="ghost" onClick={() => setOpen(true)} disabled={!active}>
            {active ? "Try a test order" : "Log in first"}
          </Button>
        )}
      </div>
      <p className="connect-help">
        Optional. Places a real 1-share buy below the market so it stays open, then cancels it. Nothing is kept here
        afterwards.
      </p>
      {expanded && active && (
        <TestOrderForm
          key={leftOpen?.id ?? "new"}
          account={account}
          defaultSymbol={defaultSymbol}
          onSessionLost={onSessionLost}
          initial={leftOpen}
          onClose={() => {
            setOpen(false);
            pending.setData([]);
          }}
        />
      )}
    </section>
  );
}

function TestOrderForm({
  account,
  defaultSymbol,
  onSessionLost,
  initial,
  onClose,
}: Props & { initial?: TestOrder; onClose: () => void }) {
  const [symbol, setSymbol] = useState(defaultSymbol);
  const [previewSymbol, setPreviewSymbol] = useState(defaultSymbol);
  const preview = useApi<TestOrderPreview>(
    `/accounts/${account.id}/test-order/preview?symbol=${encodeURIComponent(previewSymbol)}`,
  );
  const [order, setOrder] = useState<TestOrder | undefined>(initial);
  const [price, setPrice] = useState<string | null>(null);
  const [afterMarket, setAfterMarket] = useState<boolean | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState<"place" | "cancel" | "refresh" | null>(null);

  const shownPrice = price ?? preview.data?.suggested_price ?? "";
  const amo = afterMarket ?? preview.data?.after_market ?? false;

  function handleError(error: unknown) {
    const apiError = error instanceof ApiError ? error : null;
    setErrors(apiError?.fields ?? {});
    setFailure(apiError?.message ?? "Something went wrong. Try again.");
    if (apiError?.status === 409 && /log in/i.test(apiError.message)) onSessionLost();
  }

  async function place(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrors({});
    setFailure(null);
    if (!shownPrice) {
      setErrors({ price: "Enter a price below the market." });
      return;
    }
    setBusy("place");
    try {
      setOrder(
        await api<TestOrder>(`/accounts/${account.id}/test-orders`, {
          body: { symbol, price: shownPrice, after_market: amo },
        }),
      );
    } catch (error) {
      handleError(error);
    } finally {
      setBusy(null);
    }
  }

  async function act(action: "refresh" | "cancel") {
    if (!order) return;
    setFailure(null);
    setBusy(action);
    try {
      setOrder(await api<TestOrder>(`/test-orders/${order.id}/${action}`, { method: "POST" }));
    } catch (error) {
      handleError(error);
    } finally {
      setBusy(null);
    }
  }

  if (order) {
    const state = STATE[order.state];
    const verdict =
      order.state === "cancelled"
        ? { tone: "success", text: "Placed and cancelled. This account can trade through Volrix." }
        : order.state === "filled"
          ? {
              tone: "warning",
              text: `It filled, so you now hold ${order.quantity} ${order.symbol}. Sell it at ${account.broker_name} if you don't want it.`,
            }
          : order.state === "rejected"
            ? { tone: "danger", text: order.message ?? `${account.broker_name} rejected the order.` }
            : order.state === "pending"
              ? { tone: "info", text: `${account.broker_name} accepted it. Cancel it to finish the check.` }
              : null;
    return (
      <div className="to-body">
        <div className="to-order">
          <span className="to-order-text">
            Buy {order.quantity} {order.symbol} @ {formatRupees(order.price)}
            {order.after_market && " · AMO"}
            <span className="to-order-id">Order {order.broker_order_id}</span>
          </span>
          <StatusPill tone={state.tone}>{state.label}</StatusPill>
        </div>
        {verdict && (
          <p className="to-verdict" data-tone={verdict.tone}>
            {verdict.text}
          </p>
        )}
        {failure && (
          <p className="to-verdict" data-tone="danger">
            {failure}
          </p>
        )}
        <div className="to-actions">
          {order.state === "pending" ? (
            <>
              <Button variant="ghost" size="sm" onClick={() => act("refresh")} busy={busy === "refresh"}>
                Refresh
              </Button>
              <Button
                variant="primary"
                size="sm"
                onClick={() => act("cancel")}
                busy={busy === "cancel"}
                busyLabel="Cancelling…"
                disabled={busy !== null}
              >
                Cancel order
              </Button>
            </>
          ) : (
            <Button size="sm" onClick={onClose}>
              Done
            </Button>
          )}
        </div>
      </div>
    );
  }

  const hint = preview.loading
    ? "Getting the last price…"
    : preview.data?.last_price
      ? `Last ${formatRupees(preview.data.last_price)}; suggested about 5% below.`
      : preview.error
        ? preview.error.message
        : "No price from the broker; enter one about 5% below the market.";

  return (
    <form className="to-body" onSubmit={place} noValidate>
      <div className="to-fields">
        <label className="to-field">
          <span>NSE symbol</span>
          <input
            value={symbol}
            autoComplete="off"
            spellCheck={false}
            aria-invalid={!!errors.symbol}
            onChange={(event) => setSymbol(event.target.value.toUpperCase())}
            onBlur={() => {
              if (symbol && symbol !== previewSymbol) {
                setPreviewSymbol(symbol);
                setPrice(null);
              }
            }}
          />
        </label>
        <label className="to-field">
          <span>Limit price (₹)</span>
          <input
            inputMode="decimal"
            autoComplete="off"
            value={shownPrice}
            aria-invalid={!!errors.price}
            onChange={(event) => setPrice(event.target.value)}
          />
        </label>
        <label className="to-check">
          <input type="checkbox" checked={amo} onChange={(event) => setAfterMarket(event.target.checked)} />
          After-market
        </label>
      </div>
      <p className="to-hint">
        {errors.symbol ?? errors.price ?? hint}
        {preview.data && ` ${preview.data.market_note}`}
      </p>
      {failure && (
        <p className="to-verdict" data-tone="danger">
          {failure}
        </p>
      )}
      <div className="to-actions">
        <span className="to-summary">
          Real order on {account.label}: buy 1 {symbol || "share"} at {shownPrice ? formatRupees(shownPrice) : "—"}
          {amo ? ", after-market" : ""}.
        </span>
        <Button variant="ghost" size="sm" onClick={onClose} disabled={busy !== null}>
          Cancel
        </Button>
        <Button
          variant="primary"
          size="sm"
          type="submit"
          busy={busy === "place"}
          busyLabel="Placing…"
          disabled={busy !== null || !symbol}
        >
          Place test order
        </Button>
      </div>
    </form>
  );
}
