"use client";

import { useState, type FormEvent } from "react";

import { ApiError, unattendedApi, type UnattendedItem } from "@/lib/api";
import { formatIstFull } from "@/lib/format";
import { day, exact, isNumber, money, toneFor } from "@/lib/performance";
import { useApi } from "@/lib/use-api";

import { ConnDialog } from "./conn-dialog";
import { Button, EmptyState, Notice, Skeleton } from "./ui";

const IST_OFFSET_MS = 330 * 60_000;

function toIstInput(value: string | null | undefined): string {
  if (!value) return "";
  const time = Date.parse(value);
  return Number.isNaN(time) ? "" : new Date(time + IST_OFFSET_MS).toISOString().slice(0, 16);
}

function fromIstInput(value: string): string | undefined {
  if (!value) return undefined;
  const time = Date.parse(`${value}:00+05:30`);
  return Number.isNaN(time) ? undefined : new Date(time).toISOString();
}

function quantity(value: number): string {
  return value.toLocaleString("en-US", { maximumFractionDigits: 6 });
}

function price(value: number | null | undefined, currency: string): string {
  if (!isNumber(value)) return "—";
  return value.toLocaleString(currency === "USD" ? "en-US" : "en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: currency === "USD" ? 6 : 2,
  });
}

function keyOf(item: UnattendedItem): string {
  return `${item.leg_uid}-${item.account_id}`;
}

function ExitForm({
  item,
  onSaved,
  onCancel,
}: {
  item: UnattendedItem;
  onSaved: () => void;
  onCancel?: () => void;
}) {
  const id = keyOf(item);
  const [exitPrice, setExitPrice] = useState(
    item.manual ? String(item.manual.exit_price) : isNumber(item.last_price) ? String(item.last_price) : "",
  );
  const [exitAt, setExitAt] = useState(toIstInput(item.manual?.exit_at ?? item.suggested_exit_at));
  const [note, setNote] = useState(item.manual?.note ?? "");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const value = Number(exitPrice);
  const valid = exitPrice.trim() !== "" && Number.isFinite(value) && value > 0;
  const preview =
    valid && isNumber(item.entry_avg) ? (value - item.entry_avg) * item.open_qty * (item.side === "sell" ? -1 : 1) : null;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!valid) return;
    setBusy(true);
    setProblem(null);
    try {
      const trimmed = note.trim();
      await unattendedApi.close(item.leg_uid, item.account_id, {
        exit_price: value,
        ...(fromIstInput(exitAt) ? { exit_at: fromIstInput(exitAt) } : {}),
        ...(trimmed ? { note: trimmed } : {}),
      });
      onSaved();
    } catch (error) {
      setProblem(error instanceof ApiError ? error.message : "Couldn't save the exit.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="pf-un-form" onSubmit={submit}>
      <label className="pf-plan-field">
        <span>Exit price</span>
        <input
          id={`${id}-price`}
          type="number"
          inputMode="decimal"
          min="0"
          step="any"
          required
          value={exitPrice}
          aria-invalid={exitPrice.trim() !== "" && !valid ? true : undefined}
          onChange={(event) => setExitPrice(event.target.value)}
        />
      </label>
      <label className="pf-plan-field">
        <span>Exit time (IST)</span>
        <input type="datetime-local" step="60" value={exitAt} onChange={(event) => setExitAt(event.target.value)} />
      </label>
      <label className="pf-plan-field pf-un-note">
        <span>Note</span>
        <input maxLength={200} placeholder="Optional" value={note} onChange={(event) => setNote(event.target.value)} />
      </label>
      <div className="pf-un-actions">
        <span className="pf-un-preview">
          Gross{" "}
          <b data-tone={toneFor(preview)} title={preview !== null ? exact(preview, item.currency) : undefined}>
            {preview !== null ? money(preview, item.currency) : "—"}
          </b>
        </span>
        {onCancel && (
          <button type="button" className="pf-link" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
        )}
        <Button type="submit" size="sm" variant="primary" busy={busy} disabled={!valid}>
          Save
        </Button>
      </div>
      {problem && <p className="field-error pf-un-problem">{problem}</p>}
    </form>
  );
}

function Facts({ item }: { item: UnattendedItem }) {
  const unit = item.open_lots === 1 ? "lot" : "lots";
  return (
    <div className="pf-un-head">
      <div className="pf-un-title">
        <strong>
          {item.strategy_name}
          {item.leg_name ? ` · ${item.leg_name}` : ""}
        </strong>
        <span className="pf-faint">{item.account}</span>
      </div>
      <p className="pf-un-facts">
        <span className="pf-cell-main">{item.display ?? item.instrument}</span>
        <span className="pf-side" data-side={item.side}>
          {item.side === "sell" ? "Sell" : "Buy"}
        </span>
        <span>
          {quantity(item.open_lots)} {unit} · qty {quantity(item.open_qty)}
        </span>
        <span>Entry {price(item.entry_avg, item.currency)}</span>
        <span>{day(item.trade_date)}</span>
      </p>
    </div>
  );
}

function OpenItem({ item, onChanged }: { item: UnattendedItem; onChanged: () => void }) {
  return (
    <li className="pf-un-item">
      <Facts item={item} />
      <p className="pf-un-reason">{item.reason}</p>
      <ExitForm item={item} onSaved={onChanged} />
    </li>
  );
}

function ClosedItem({ item, onChanged }: { item: UnattendedItem; onChanged: () => void }) {
  const [editing, setEditing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const manual = item.manual;
  if (!manual) return null;

  async function remove() {
    setBusy(true);
    setProblem(null);
    try {
      await unattendedApi.remove(item.leg_uid, item.account_id);
      onChanged();
    } catch (error) {
      setProblem(error instanceof ApiError ? error.message : "Couldn't remove the exit.");
      setBusy(false);
    }
  }

  return (
    <li className="pf-un-item" data-closed="">
      <Facts item={item} />
      {editing ? (
        <ExitForm item={item} onSaved={onChanged} onCancel={() => setEditing(false)} />
      ) : (
        <div className="pf-un-closed">
          <p className="pf-un-facts">
            <span>
              Exit <b>{price(manual.exit_price, item.currency)}</b>
            </span>
            <span title={formatIstFull(manual.exit_at)}>{formatIstFull(manual.exit_at)}</span>
            <span>
              Net{" "}
              <b data-tone={toneFor(manual.net_pnl)} title={exact(manual.net_pnl, item.currency)}>
                {money(manual.net_pnl, item.currency)}
              </b>
            </span>
          </p>
          {manual.note && <p className="pf-un-reason">{manual.note}</p>}
          <div className="pf-un-actions">
            {confirming ? (
              <>
                <span className="pf-faint">Remove this exit? The trade leaves the report.</span>
                <button type="button" className="pf-link" disabled={busy} onClick={() => setConfirming(false)}>
                  Cancel
                </button>
                <Button size="sm" variant="danger" busy={busy} onClick={() => void remove()}>
                  Remove
                </Button>
              </>
            ) : (
              <>
                <button type="button" className="pf-link" onClick={() => setEditing(true)}>
                  Edit
                </button>
                <button type="button" className="pf-link pf-link-danger" onClick={() => setConfirming(true)}>
                  Remove
                </button>
              </>
            )}
          </div>
          {problem && <p className="field-error">{problem}</p>}
        </div>
      )}
    </li>
  );
}

function UnattendedList({
  items,
  error,
  onChanged,
}: {
  items: UnattendedItem[] | undefined;
  error: ApiError | undefined;
  onChanged: () => void;
}) {
  if (error && !items) return <Notice tone="danger">{error.message}</Notice>;
  if (!items) return <Skeleton lines={4} />;
  const open = items.filter((item) => !item.manual);
  const closed = items.filter((item) => item.manual);
  if (items.length === 0) {
    return (
      <EmptyState title="Nothing unattended">
        Open intraday positions after their session, rejected exits and legs needing attention show up here.
      </EmptyState>
    );
  }
  return (
    <>
      {open.length > 0 && (
        <ul className="pf-un-list">
          {open.map((item) => (
            <OpenItem key={keyOf(item)} item={item} onChanged={onChanged} />
          ))}
        </ul>
      )}
      {open.length === 0 && <p className="pf-quiet">Nothing waiting for an exit price.</p>}
      {closed.length > 0 && (
        <>
          <h3 className="pf-un-sub">Closed by you</h3>
          <ul className="pf-un-list">
            {closed.map((item) => (
              <ClosedItem key={`${keyOf(item)}-${item.manual?.at ?? ""}`} item={item} onChanged={onChanged} />
            ))}
          </ul>
        </>
      )}
    </>
  );
}

export function UnattendedButton({ onChanged }: { onChanged?: () => void }) {
  const list = useApi<UnattendedItem[]>("/performance/unattended");
  const [open, setOpen] = useState(false);
  const waiting = list.data?.filter((item) => !item.manual).length ?? 0;

  function changed() {
    list.reload();
    onChanged?.();
  }

  return (
    <>
      <button
        type="button"
        className="pf-un-button"
        onClick={() => {
          list.reload();
          setOpen(true);
        }}
        title="Open positions nothing in Volrix will close"
      >
        Unattended trades
        {list.data && (
          <span className="pf-un-badge" data-tone={waiting > 0 ? "warn" : undefined}>
            {waiting}
          </span>
        )}
      </button>
      {open && (
        <ConnDialog label="Unattended trades" onClose={() => setOpen(false)} size="lg">
          <div className="pf-un">
            <header className="pf-un-intro">
              <h2>Unattended trades</h2>
              <p className="pf-faint">
                Positions still open that nothing in Volrix will close, e.g. squared off in the broker&apos;s app.
                Enter the exit price to record the trade for performance. This doesn&apos;t place an order or change
                the leg.
              </p>
            </header>
            {list.error && list.data && <Notice tone="warning">Couldn&apos;t refresh: {list.error.message}</Notice>}
            <UnattendedList items={list.data} error={list.error} onChanged={changed} />
          </div>
        </ConnDialog>
      )}
    </>
  );
}
