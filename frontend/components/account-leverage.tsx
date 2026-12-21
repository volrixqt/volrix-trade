"use client";

import { useState } from "react";

import { ApiError, api, type AccountLeverage, type LeverageProduct } from "@/lib/api";
import { useApi } from "@/lib/use-api";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { SortHeader } from "./sortable";
import { TextField } from "./text-field";
import { Button, Card, Notice, Skeleton, StatusPill } from "./ui";

function CurrentLeverage({ product, highAbove }: { product: LeverageProduct; highAbove: string }) {
  if (product.error) return <span className="text-danger">{product.error}</span>;
  if (product.current === null) return <span className="muted">Not read</span>;
  return (
    <span className="inline-status">
      <span className="mono">{product.current}x</span>
      {product.high ? (
        <StatusPill tone="warning">Above {highAbove}x</StatusPill>
      ) : (
        <StatusPill tone="success">Set</StatusPill>
      )}
    </span>
  );
}

const LEVERAGE_COLUMNS: SortColumns<LeverageProduct> = {
  symbol: (product) => product.symbol,
  current: (product) => (product.current === null ? null : Number(product.current)),
  setting: (product) => (product.setting === null ? null : Number(product.setting)),
};

export function AccountLeverageCard({ accountId, onSessionLost }: { accountId: number; onSessionLost: () => void }) {
  const leverage = useApi<AccountLeverage>(`/accounts/${accountId}/leverage`);
  const table = useSort("account-leverage", LEVERAGE_COLUMNS);
  const [draft, setDraft] = useState<Record<string, string> | null>(null);
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [message, setMessage] = useState<{ tone: "success" | "danger"; text: string } | null>(null);
  const [warning, setWarning] = useState<string | null>(null);

  const data = leverage.data;
  const values = draft ?? Object.fromEntries((data?.products ?? []).map((p) => [p.symbol, p.setting ?? ""]));
  const changed = data ? data.products.some((p) => (values[p.symbol] ?? "") !== (p.setting ?? "")) : false;
  const high = data?.products.filter((p) => p.high && p.setting === null) ?? [];

  async function save() {
    if (!data) return;
    setBusy(true);
    setErrors({});
    setMessage(null);
    setWarning(null);
    try {
      const body = Object.fromEntries(data.products.map((p) => [p.symbol, values[p.symbol]?.trim() || null]));
      const saved = await api<AccountLeverage & { warning?: string | null }>(`/accounts/${accountId}/leverage`, {
        method: "PUT",
        body: { leverage: body },
      });
      leverage.setData(saved);
      setWarning(saved.warning ?? null);
      setDraft(null);
      setMessage({ tone: "success", text: "Saved. Delta now has these leverages; Volrix sets them before each order." });
    } catch (error) {
      if (error instanceof ApiError && Object.keys(error.fields).length > 0) {
        setErrors(error.fields);
      } else {
        setMessage({ tone: "danger", text: error instanceof ApiError ? error.message : "Something went wrong." });
        if (error instanceof ApiError && error.status === 409) onSessionLost();
      }
      leverage.reload();
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card
      title="Leverage"
      description="Delta keeps a leverage per contract. Set one here and Volrix makes Delta use it before every order on that perpetual; leave it empty and Volrix leaves Delta's setting alone."
      actions={
        <Button size="sm" variant="ghost" onClick={leverage.reload} disabled={busy}>
          Read again
        </Button>
      }
    >
      {leverage.error && <Notice tone="danger">{leverage.error.message}</Notice>}
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
      {high.length > 0 && data && (
        <Notice tone="warning" title="High leverage on Delta">
          {high.map((p) => `${p.symbol} is at ${p.current}x`).join(", ")}. At {high[0].current}x a move of about{" "}
          {(100 / Number(high[0].current)).toFixed(1)}% against a position can liquidate it. Set a leverage below to
          limit it.
        </Notice>
      )}
      {!data && !leverage.error && <Skeleton lines={3} />}
      {data && (
        <>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <SortHeader table={table} column="symbol">Perpetual</SortHeader>
                  <SortHeader table={table} column="current">On Delta now</SortHeader>
                  <SortHeader table={table} column="setting">Volrix sets</SortHeader>
                </tr>
              </thead>
              <tbody>
                {table.apply(data.products).map((product) => (
                  <tr key={product.symbol}>
                    <td className="mono">{product.symbol}</td>
                    <td>
                      <CurrentLeverage product={product} highAbove={data.high_above} />
                    </td>
                    <td>
                      <TextField
                        id={`leverage-${product.symbol}`}
                        label={`${product.symbol} leverage`}
                        inputMode="decimal"
                        placeholder="Leave as on Delta"
                        value={values[product.symbol] ?? ""}
                        onChange={(event) => setDraft({ ...values, [product.symbol]: event.target.value })}
                        error={errors[`leverage.${product.symbol}`]}
                        hint={
                          product.maximum
                            ? `${product.minimum}x to ${product.maximum}x. Strategies can ask for less, never more.`
                            : undefined
                        }
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {errors.leverage && <Notice tone="danger">{errors.leverage}</Notice>}
          {warning && <Notice tone="warning">{warning}</Notice>}
          <p className="field-hint">
            Options keep Delta&apos;s own leverage: Volrix doesn&apos;t change it.
          </p>
          <div className="button-row">
            <Button variant="primary" onClick={save} busy={busy} busyLabel="Saving…" disabled={!changed || busy}>
              Save leverage
            </Button>
            {changed && (
              <Button variant="ghost" onClick={() => setDraft(null)} disabled={busy}>
                Undo changes
              </Button>
            )}
          </div>
        </>
      )}
    </Card>
  );
}
