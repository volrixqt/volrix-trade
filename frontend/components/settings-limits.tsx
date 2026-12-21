"use client";

import { Fragment, useState, type FormEvent } from "react";

import { ApiError, api, toApiError } from "@/lib/api";
import { formatCount, formatDate } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { FormAlert } from "./form-alert";
import { ChevronIcon } from "./icons";
import { SortHeader } from "./sortable";
import { Button, Card, Notice, Skeleton, StatusPill } from "./ui";

type Kind = "OPT" | "FUT";

type LimitChange = {
  expiry: string;
  lot_size: number | null;
  freeze_qty: number | null;
  max_order_qty: number | null;
};

type Limit = {
  name: string;
  segment: string;
  types: string[];
  lot_size: number | null;
  nearest_expiry: string | null;
  expiry_count: number;
  underlying_key: string | null;
  freeze_qty: number | null;
  max_order_qty: number | null;
  limit_changes: LimitChange[];
};

type Expiry = {
  expiry: string;
  lot_size: number | null;
  freeze_qty: number | null;
  max_order_qty: number | null;
};

type Override = {
  id: number;
  segment: string;
  underlying: string;
  kind: Kind | null;
  expiry: string;
  onward: boolean;
  lot_size: number | null;
  max_order_qty: number | null;
  note: string | null;
  active: boolean;
};

type Row = Expiry & { kind: Kind };

const SEGMENTS = [
  { value: "NSE_FO", label: "NSE F&O" },
  { value: "BSE_FO", label: "BSE F&O" },
  { value: "MCX_FO", label: "MCX" },
];

const KIND_LABEL: Record<Kind, string> = { OPT: "Options", FUT: "Futures" };

function isIndex(item: Limit): boolean {
  return Boolean(item.underlying_key?.includes("_INDEX:"));
}

function lots(qty: number | null, lot: number | null): string {
  if (!qty || !lot) return "";
  const count = Math.floor(qty / lot);
  return `${formatCount(count)} lot${count === 1 ? "" : "s"}`;
}

function covers(override: Override, segment: string, name: string, row: Row): boolean {
  return (
    override.segment === segment &&
    override.underlying === name &&
    (override.kind === null || override.kind === row.kind) &&
    (override.expiry === row.expiry || (override.onward && row.expiry >= override.expiry))
  );
}

function overrideText(override: Override): string {
  const parts = [];
  if (override.lot_size) parts.push(`lot ${formatCount(override.lot_size)}`);
  if (override.max_order_qty) parts.push(`largest ${formatCount(override.max_order_qty)}`);
  return parts.join(" · ");
}

const LIMIT_COLUMNS: SortColumns<Limit> = {
  name: (item) => item.name,
  lot: (item) => item.lot_size || null,
  freeze: (item) => item.freeze_qty || null,
  largest: (item) => item.max_order_qty || null,
  expiry: (item) => (item.nearest_expiry ? Date.parse(item.nearest_expiry) : null),
};

export function LimitsCard() {
  const [segment, setSegment] = useState("NSE_FO");
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const data = useApi<{ date: string; results: Limit[] }>(`/instruments/underlyings?segment=${segment}&limit=5000`);
  const overrides = useApi<{ date: string; overrides: Override[] }>("/contract-overrides");
  const table = useSort("settings-limits", LIMIT_COLUMNS);
  const wanted = query.trim().toUpperCase();
  const all = overrides.data?.overrides ?? [];
  const rows = table.apply(
    (data.data?.results ?? [])
      .filter((item) => item.segment === segment && (!wanted || item.name.toUpperCase().includes(wanted)))
      .sort((a, b) => Number(isIndex(b)) - Number(isIndex(a)) || a.name.localeCompare(b.name)),
  );
  const changed = () => {
    overrides.reload();
    data.reload();
  };

  return (
    <Card
      title="Lot sizes & freeze limits"
      description={`Each expiry has its own lot size and freeze limit; bigger orders are split by the limit of the contract's own expiry${data.data ? `. Lists of ${formatDate(data.data.date)}` : ""}. Open an underlying to see every expiry, or to override a value the exchange changed before the contract files show it.`}
    >
      <OverrideList overrides={all} onChanged={changed} />
      <div className="limits-filters">
        <div className="toggle-row" role="radiogroup" aria-label="Segment">
          {SEGMENTS.map((option) => (
            <button
              key={option.value}
              type="button"
              role="radio"
              className="toggle-chip"
              aria-checked={segment === option.value}
              onClick={() => {
                setSegment(option.value);
                setOpen(null);
              }}
            >
              {option.label}
            </button>
          ))}
        </div>
        <input
          id="limits-search"
          type="search"
          className="limits-search"
          placeholder="Filter by name"
          aria-label="Filter underlyings by name"
          autoComplete="off"
          spellCheck={false}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
      </div>
      {data.error && <Notice tone="danger">{data.error.message}</Notice>}
      {!data.data && !data.error && <Skeleton lines={6} />}
      {data.data && rows.length === 0 && (
        <p className="muted">{wanted ? `Nothing matches “${query.trim()}”.` : "No underlyings in this segment."}</p>
      )}
      {rows.length > 0 && (
        <div className="table-scroll limits-table">
          <table className="data-table">
            <thead>
              <tr>
                <SortHeader table={table} column="name">Underlying</SortHeader>
                <SortHeader table={table} column="lot" className="num" end>
                  Lot size
                </SortHeader>
                <SortHeader table={table} column="freeze" className="num" end>
                  Freeze qty
                </SortHeader>
                <SortHeader table={table} column="largest" className="num" end>
                  Largest order
                </SortHeader>
                <SortHeader table={table} column="expiry">Nearest expiry</SortHeader>
                <th scope="col">Expiries</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((item) => {
                const expanded = open === item.name;
                const overridden = all.filter((o) => o.segment === item.segment && o.underlying === item.name);
                return (
                  <Fragment key={item.name}>
                    <tr>
                      <td>
                        <button
                          type="button"
                          className="limits-toggle"
                          aria-expanded={expanded}
                          onClick={() => setOpen(expanded ? null : item.name)}
                        >
                          <ChevronIcon size={13} className="limits-chevron" />
                          <span className="cell-title">{item.name}</span>
                          {isIndex(item) && <span className="cell-meta"> · Index</span>}
                        </button>
                      </td>
                      <td className="num">{item.lot_size ? formatCount(item.lot_size) : "—"}</td>
                      <td className="num">{item.freeze_qty ? formatCount(item.freeze_qty) : "—"}</td>
                      <td className="num">
                        {item.max_order_qty ? (
                          <>
                            {formatCount(item.max_order_qty)}
                            <span className="cell-meta"> · {lots(item.max_order_qty, item.lot_size)}</span>
                          </>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td>{item.nearest_expiry ? formatDate(item.nearest_expiry) : "—"}</td>
                      <td>
                        {formatCount(item.expiry_count)}
                        {item.limit_changes.length > 0 && <span className="cell-meta"> · values differ</span>}
                        {overridden.length > 0 && <span className="cell-meta"> · {overridden.length} overridden</span>}
                      </td>
                    </tr>
                    {expanded && (
                      <tr className="limits-detail">
                        <td colSpan={6}>
                          <ExpiryLimits item={item} overrides={all} onChanged={changed} />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

function OverrideList({ overrides, onChanged }: { overrides: Override[]; onChanged: () => void }) {
  const [busy, setBusy] = useState<number | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  if (overrides.length === 0) return null;

  async function remove(override: Override) {
    if (!window.confirm(`Remove the override for ${override.underlying} ${formatDate(override.expiry)}? Its contracts go back to the contract files' values.`)) return;
    setBusy(override.id);
    setFailure(null);
    try {
      await api(`/contract-overrides/${override.id}`, { method: "DELETE" });
      onChanged();
    } catch (error) {
      setFailure(toApiError(error, "Couldn't remove the override. Try again.").message);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="limits-overrides">
      <p className="field-label">Your overrides</p>
      {failure && <FormAlert>{failure}</FormAlert>}
      <ul>
        {overrides.map((override) => (
          <li key={override.id}>
            <span>
              <span className="cell-title">{override.underlying}</span>{" "}
              {override.kind ? KIND_LABEL[override.kind].toLowerCase() : "options and futures"},{" "}
              {formatDate(override.expiry)}
              {override.onward ? " and later" : ""}: {overrideText(override)}
              {override.note && <span className="cell-meta"> · {override.note}</span>}
            </span>
            {!override.active && <StatusPill tone="neutral">Expired</StatusPill>}
            <Button size="sm" variant="ghost" busy={busy === override.id} onClick={() => remove(override)}>
              Remove
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ExpiryLimits({
  item,
  overrides,
  onChanged,
}: {
  item: Limit;
  overrides: Override[];
  onChanged: () => void;
}) {
  const base = `/instruments/expiries?underlying=${encodeURIComponent(item.name)}&segment=${item.segment}`;
  const hasOptions = item.types.includes("CE") || item.types.includes("PE");
  const hasFutures = item.types.includes("FUT");
  const options = useApi<{ expiries: Expiry[] }>(hasOptions ? `${base}&type=OPT` : null);
  const futures = useApi<{ expiries: Expiry[] }>(hasFutures ? `${base}&type=FUT` : null);
  const [editing, setEditing] = useState<{ row: Row; override: Override | null } | null>(null);
  const error = options.error ?? futures.error;
  const loading = (hasOptions && !options.data) || (hasFutures && !futures.data);
  const rows: Row[] = [
    ...(options.data?.expiries ?? []).map((e) => ({ ...e, kind: "OPT" as Kind })),
    ...(futures.data?.expiries ?? []).map((e) => ({ ...e, kind: "FUT" as Kind })),
  ].sort((a, b) => a.expiry.localeCompare(b.expiry) || a.kind.localeCompare(b.kind));

  const saved = () => {
    setEditing(null);
    options.reload();
    futures.reload();
    onChanged();
  };

  if (error) return <Notice tone="danger">{error.message}</Notice>;
  if (loading) return <Skeleton lines={3} />;
  return (
    <div className="limits-expiries">
      <table className="data-table">
        <thead>
          <tr>
            <th scope="col">Expiry</th>
            <th scope="col">Type</th>
            <th scope="col" className="num">Lot size</th>
            <th scope="col" className="num">Freeze qty</th>
            <th scope="col" className="num">Largest order</th>
            <th scope="col">Source</th>
            <th scope="col">
              <span className="visually-hidden">Action</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const matching = overrides.filter((o) => covers(o, item.segment, item.name, row));
            const override = matching.length ? matching[matching.length - 1] : null;
            const key = `${row.kind}-${row.expiry}`;
            const open = editing !== null && `${editing.row.kind}-${editing.row.expiry}` === key;
            return (
              <Fragment key={key}>
                <tr className={open ? "limits-row-open" : undefined}>
                  <td>{formatDate(row.expiry)}</td>
                  <td>{KIND_LABEL[row.kind]}</td>
                  <td className="num">{row.lot_size ? formatCount(row.lot_size) : "—"}</td>
                  <td className="num">{row.freeze_qty ? formatCount(row.freeze_qty) : "—"}</td>
                  <td className="num">
                    {row.max_order_qty ? (
                      <>
                        {formatCount(row.max_order_qty)}
                        <span className="cell-meta"> · {lots(row.max_order_qty, row.lot_size)}</span>
                      </>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td>
                    {override ? <StatusPill tone="warning">Your override</StatusPill> : <span className="muted">Contract file</span>}
                  </td>
                  <td className="limits-action">
                    <Button
                      size="sm"
                      variant="ghost"
                      aria-expanded={open}
                      onClick={() => setEditing(open ? null : { row, override })}
                    >
                      {open ? "Close" : override ? "Change" : "Override"}
                    </Button>
                  </td>
                </tr>
                {open && editing && (
                  <tr className="limits-edit">
                    <td colSpan={7}>
                      <OverrideForm
                        item={item}
                        row={editing.row}
                        override={editing.override}
                        onDone={saved}
                        onCancel={() => setEditing(null)}
                      />
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function OverrideForm({
  item,
  row,
  override,
  onDone,
  onCancel,
}: {
  item: Limit;
  row: Row;
  override: Override | null;
  onDone: () => void;
  onCancel: () => void;
}) {
  const id = `override-${row.kind}-${row.expiry}`;
  const [lot, setLot] = useState(override?.lot_size ? String(override.lot_size) : "");
  const [largest, setLargest] = useState(override?.max_order_qty ? String(override.max_order_qty) : "");
  const [scope, setScope] = useState<Kind | "BOTH">(override ? (override.kind ?? "BOTH") : row.kind);
  const [onward, setOnward] = useState(override?.onward ?? false);
  const [note, setNote] = useState(override?.note ?? "");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState<"save" | "remove" | null>(null);

  function whole(text: string): number | null | undefined {
    const value = text.trim();
    if (!value) return null;
    return /^\d+$/.test(value) && Number(value) > 0 ? Number(value) : undefined;
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    const lotSize = whole(lot);
    const maxQty = whole(largest);
    const local: Record<string, string> = {};
    if (lotSize === undefined) local.lot_size = "Use a whole number above 0.";
    if (maxQty === undefined) local.max_order_qty = "Use a whole number above 0.";
    if (lotSize === null && maxQty === null) local.lot_size = "Set a lot size, a largest order or both.";
    setErrors(local);
    if (Object.keys(local).length > 0) return;
    setBusy("save");
    const body = {
      segment: item.segment,
      underlying: item.name,
      kind: scope === "BOTH" ? null : scope,
      expiry: override ? override.expiry : row.expiry,
      onward,
      lot_size: lotSize,
      max_order_qty: maxQty,
      note: note.trim() || null,
    };
    try {
      await api(override ? `/contract-overrides/${override.id}` : "/contract-overrides", {
        method: override ? "PUT" : "POST",
        body,
      });
      onDone();
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      if (apiError && Object.keys(apiError.fields).length > 0) setErrors(apiError.fields);
      else setFailure(toApiError(error, "Couldn't save the override. Try again.").message);
    } finally {
      setBusy(null);
    }
  }

  async function remove() {
    if (!override) return;
    setBusy("remove");
    setFailure(null);
    try {
      await api(`/contract-overrides/${override.id}`, { method: "DELETE" });
      onDone();
    } catch (error) {
      setFailure(toApiError(error, "Couldn't remove the override. Try again.").message);
    } finally {
      setBusy(null);
    }
  }

  const expiry = formatDate(override ? override.expiry : row.expiry);
  const lotNow = whole(lot) || row.lot_size;
  const largestNow = whole(largest);
  const fit = largestNow && lotNow ? Math.floor(largestNow / lotNow) : null;
  return (
    <form className="limits-panel" onSubmit={submit} noValidate>
      <div className="limits-panel-head">
        <p className="limits-panel-title">
          {override ? "Change override" : "Override"} · {item.name} {scope === "BOTH" ? "options and futures" : KIND_LABEL[scope].toLowerCase()} ·{" "}
          {expiry}
          {onward ? " and later" : ""}
        </p>
        <p className="limits-panel-now">
          Now: lot {row.lot_size ? formatCount(row.lot_size) : "—"} · largest order{" "}
          {row.max_order_qty ? `${formatCount(row.max_order_qty)} (${lots(row.max_order_qty, row.lot_size)})` : "—"}
        </p>
      </div>
      {failure && <FormAlert>{failure}</FormAlert>}
      <div className="limits-panel-fields">
        <div className="limits-field">
          <label htmlFor={`${id}-lot`}>Lot size</label>
          <input
            id={`${id}-lot`}
            inputMode="numeric"
            placeholder={row.lot_size ? String(row.lot_size) : ""}
            value={lot}
            aria-invalid={errors.lot_size ? true : undefined}
            onChange={(event) => setLot(event.target.value)}
          />
          {errors.lot_size ? <p className="field-error">{errors.lot_size}</p> : <p className="field-hint">Empty keeps the file&apos;s</p>}
        </div>
        <div className="limits-field">
          <label htmlFor={`${id}-largest`}>Largest order (units)</label>
          <input
            id={`${id}-largest`}
            inputMode="numeric"
            placeholder={row.max_order_qty ? String(row.max_order_qty) : ""}
            value={largest}
            aria-invalid={errors.max_order_qty ? true : undefined}
            onChange={(event) => setLargest(event.target.value)}
          />
          {errors.max_order_qty ? (
            <p className="field-error">{errors.max_order_qty}</p>
          ) : (
            <p className="field-hint">
              {fit !== null ? `${formatCount(fit)} lot${fit === 1 ? "" : "s"} per order` : "The exchange's freeze limit"}
            </p>
          )}
        </div>
        <div className="limits-field">
          <label htmlFor={`${id}-scope`}>Applies to</label>
          <select
            id={`${id}-scope`}
            value={scope}
            aria-invalid={errors.kind ? true : undefined}
            onChange={(event) => setScope(event.target.value as Kind | "BOTH")}
          >
            <option value="OPT">Options</option>
            <option value="FUT">Futures</option>
            <option value="BOTH">Options and futures</option>
          </select>
          {errors.kind && <p className="field-error">{errors.kind}</p>}
        </div>
        <div className="limits-field limits-field-note">
          <label htmlFor={`${id}-note`}>Note</label>
          <input
            id={`${id}-note`}
            maxLength={200}
            placeholder="e.g. NSE circular of 1 Dec"
            value={note}
            onChange={(event) => setNote(event.target.value)}
          />
        </div>
      </div>
      <label className="limits-onward">
        <input type="checkbox" checked={onward} onChange={(event) => setOnward(event.target.checked)} />
        <span>Also every expiry after {expiry}</span>
      </label>
      {errors.expiry && <p className="field-error">{errors.expiry}</p>}
      <div className="limits-panel-foot">
        <p className="field-hint">
          Used for order splitting, strategy sizing and every list until you remove it.
        </p>
        <div className="limits-panel-actions">
          {override && (
            <Button variant="danger" size="sm" busy={busy === "remove"} onClick={remove}>
              Remove
            </Button>
          )}
          <Button variant="ghost" size="sm" onClick={onCancel}>
            Cancel
          </Button>
          <Button variant="primary" type="submit" size="sm" busy={busy === "save"} busyLabel="Saving…">
            {override ? "Save" : "Add override"}
          </Button>
        </div>
      </div>
    </form>
  );
}
