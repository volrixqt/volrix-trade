"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";

import { api, toApiError } from "@/lib/api";
import {
  NEAREST,
  change,
  expiryLabel,
  straddleId,
  useTicker,
  type StraddlePrice,
  type SymbolPrice,
  type TickerSettings,
  type TickerItem,
  type TickerStraddle,
  type TickerSymbol,
} from "@/lib/ticker";
import { useApi } from "@/lib/use-api";

import { CloseIcon, PencilIcon } from "./icons";
import { priceText, tone } from "./mtm-chart";
import { StraddleChart } from "./straddle-chart";
import {
  ExpirySelect,
  SymbolPicker,
  UnderlyingChooser,
  expiriesOf,
  kindName,
  segmentName,
  type Universe,
} from "./ticker-pickers";

const FLASH_MS = 700;

function useFlash(value: number | null | undefined): "up" | "down" | undefined {
  const previous = useRef(value);
  const [flash, setFlash] = useState<{ dir: "up" | "down"; at: number } | null>(null);
  useEffect(() => {
    const before = previous.current;
    previous.current = value;
    if (before === null || before === undefined || value === null || value === undefined || before === value) return;
    setFlash({ dir: value > before ? "up" : "down", at: Date.now() });
    const timer = window.setTimeout(() => setFlash(null), FLASH_MS);
    return () => window.clearTimeout(timer);
  }, [value]);
  return flash?.dir;
}

function digitsFor(price: number | null | undefined): number {
  if (price === null || price === undefined) return 2;
  return Math.abs(price) >= 10_000 ? 1 : 2;
}

const fixedFormats = new Map<number, Intl.NumberFormat>();

function fixedText(value: number, digits = 2): string {
  let format = fixedFormats.get(digits);
  if (!format) {
    format = new Intl.NumberFormat("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
    fixedFormats.set(digits, format);
  }
  return format.format(value);
}

function Steady({ text }: { text: string }) {
  return (
    <span className="tk-steady">
      <span className="tk-steady-room" aria-hidden="true">
        {text.replace(/\d/g, "0")}
      </span>
      <span>{text}</span>
    </span>
  );
}

function Change({ price, base }: { price: number | null | undefined; base: number | null | undefined }) {
  const moved = change(price, base);
  if (!moved) return <span className="tk-change db-muted">–</span>;
  const sign = moved.amount > 0 ? "+" : moved.amount < 0 ? "−" : "";
  return (
    <span className="tk-change" data-tone={tone(moved.amount)}>
      <span className="tk-amount">
        <Steady text={`${sign}${fixedText(Math.abs(moved.amount), digitsFor(price))}`} />
      </span>{" "}
      <span className="tk-percent">
        <Steady text={`${sign}${Math.abs(moved.percent).toFixed(2)}%`} />
      </span>
    </span>
  );
}

function SymbolTile({ symbol, quote }: { symbol: TickerSymbol; quote: SymbolPrice | undefined }) {
  const price = quote?.price ?? null;
  const flash = useFlash(price);
  return (
    <li className="tk-item" title={`${quote?.symbol ?? symbol.label} · ${symbol.key}`}>
      <span className="tk-label">{symbol.label}</span>
      <span className="tk-price" data-flash={flash}>
        {price === null ? "–" : <Steady text={fixedText(price, digitsFor(price))} />}
      </span>
      <Change price={price} base={quote?.prev_close} />
    </li>
  );
}

function StraddleTile({
  spec,
  quote,
  onOpen,
}: {
  spec: TickerStraddle;
  quote: StraddlePrice | undefined;
  onOpen: () => void;
}) {
  const price = quote?.price ?? null;
  const flash = useFlash(price);
  const expiry = quote?.expiry ?? spec.expiry;
  return (
    <li className="tk-item tk-straddle">
      <button
        type="button"
        onClick={onOpen}
        title={
          quote?.error ??
          `${spec.underlying} ATM straddle, ${expiryLabel(expiry)} expiry${
            quote?.ce !== undefined ? ` · CE ${priceText(quote.ce)} + PE ${priceText(quote.pe ?? 0)}` : ""
          } · change from the day's first minute · open the chart`
        }
      >
        <span className="tk-label">
          {spec.underlying} ATM <span className="db-muted">{expiryLabel(expiry)}</span>
        </span>
        <span className="tk-price" data-flash={flash}>
          {quote?.error ? "n/a" : price === null ? "–" : <Steady text={fixedText(price)} />}
        </span>
        {quote?.strike !== undefined ? (
          <span className="tk-strike">
            <span className="tk-strike-at">{priceText(quote.strike)}</span> <Change price={price} base={quote.open} />
          </span>
        ) : (
          <span className="tk-change db-muted">{quote?.error ? "no chain" : "waiting"}</span>
        )}
      </button>
    </li>
  );
}

const MAX_SYMBOLS = 24;
const RETRY_SETTINGS_MS = 5000;
const MAX_STRADDLES = 12;

function moveItem<T>(list: T[], from: number, to: number): T[] {
  if (to < 0 || to >= list.length || from === to) return list;
  const next = [...list];
  const [item] = next.splice(from, 1);
  next.splice(to, 0, item);
  return next;
}

type Drag = { index: number; shift: number };

function useDragOrder(onMove: (from: number, to: number) => void) {
  const list = useRef<HTMLUListElement>(null);
  const [drag, setDrag] = useState<Drag | null>(null);
  const current = useRef<Drag | null>(null);
  const grab = useRef(0);
  const settled = useRef(true);

  useLayoutEffect(() => {
    settled.current = true;
  });

  function rows(): HTMLElement[] {
    return Array.from(list.current?.children ?? []) as HTMLElement[];
  }

  function show(next: Drag | null) {
    current.current = next;
    settled.current = false;
    setDrag(next);
  }

  function begin(index: number, event: ReactPointerEvent<HTMLElement>) {
    if (event.button !== 0) return;
    const row = rows()[index];
    if (!row) return;
    event.preventDefault();
    grab.current = event.clientY - row.getBoundingClientRect().top;
    event.currentTarget.setPointerCapture(event.pointerId);
    show({ index, shift: 0 });
  }

  function follow(event: ReactPointerEvent<HTMLElement>) {
    const state = current.current;
    if (!state || !settled.current) return;
    const all = rows();
    const row = all[state.index];
    if (!row) return;
    const natural = row.getBoundingClientRect().top - state.shift;
    let shift = event.clientY - grab.current - natural;
    const middle = natural + shift + row.offsetHeight / 2;
    let target = state.index;
    for (let n = state.index - 1; n >= 0; n--) {
      const box = all[n].getBoundingClientRect();
      if (middle < box.top + box.height / 2) target = n;
      else break;
    }
    for (let n = state.index + 1; n < all.length; n++) {
      const box = all[n].getBoundingClientRect();
      if (middle > box.top + box.height / 2) target = n;
      else break;
    }
    if (target !== state.index) {
      const passed = target > state.index ? all.slice(state.index + 1, target + 1) : all.slice(target, state.index);
      const height = passed.reduce((sum, item) => sum + item.offsetHeight, 0);
      shift += target > state.index ? -height : height;
      onMove(state.index, target);
    }
    show({ index: target, shift });
  }

  function finish() {
    if (current.current) show(null);
  }

  return { list, drag, begin, follow, finish };
}

function GripIcon() {
  return (
    <svg viewBox="0 0 12 18" width="10" height="15" aria-hidden="true">
      {[3, 9].map((x) => [3, 9, 15].map((y) => <circle key={`${x}-${y}`} cx={x} cy={y} r="1.5" fill="currentColor" />))}
    </svg>
  );
}

function DragHandle({
  index,
  count,
  name,
  dragging,
  onMove,
}: {
  index: number;
  count: number;
  name: string;
  dragging: Pick<ReturnType<typeof useDragOrder>, "begin" | "follow" | "finish">;
  onMove: (from: number, to: number) => void;
}) {
  return (
    <button
      type="button"
      className="tk-grip"
      aria-label={`Move ${name}: drag, or use the up and down arrow keys`}
      title="Drag to reorder"
      onPointerDown={(event) => dragging.begin(index, event)}
      onPointerMove={dragging.follow}
      onPointerUp={dragging.finish}
      onPointerCancel={dragging.finish}
      onLostPointerCapture={dragging.finish}
      onKeyDown={(event) => {
        if (event.key === "ArrowUp" && index > 0) {
          event.preventDefault();
          onMove(index, index - 1);
        } else if (event.key === "ArrowDown" && index < count - 1) {
          event.preventDefault();
          onMove(index, index + 1);
        }
      }}
    >
      <GripIcon />
    </button>
  );
}

function itemId(item: TickerItem): string {
  return item.kind === "symbol" ? `s:${item.key}` : `x:${straddleId(item)}`;
}

type Entry = { uid: number; item: TickerItem };

let uids = 0;

function nextUid(): number {
  uids += 1;
  return uids;
}

function TickerEditor({
  settings,
  universe,
  onClose,
  onSaved,
}: {
  settings: TickerSettings;
  universe: Universe | undefined;
  onClose: () => void;
  onSaved: (settings: TickerSettings) => void;
}) {
  const [entries, setEntries] = useState<Entry[]>(() => settings.items.map((item) => ({ uid: nextUid(), item })));
  const items = entries.map((entry) => entry.item);
  const [busy, setBusy] = useState(false);
  const reorder = (from: number, to: number) => setEntries((current) => moveItem(current, from, to));
  const { list, drag, begin, follow, finish } = useDragOrder(reorder);
  const dragging = { begin, follow, finish };
  const [error, setError] = useState<string | null>(null);
  const streamed = new Map((universe?.symbols ?? []).map((item) => [item.key, item]));
  const symbols = items.filter((item): item is Extract<TickerItem, { kind: "symbol" }> => item.kind === "symbol");
  const straddleCount = items.length - symbols.length;

  useEffect(() => {
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape" && !busy) onClose();
    }
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [busy, onClose]);

  async function run(work: () => Promise<TickerSettings>) {
    setBusy(true);
    setError(null);
    try {
      onSaved(await work());
      onClose();
    } catch (reason) {
      setError(toApiError(reason, "Couldn't save the price strip. Try again.").message);
      setBusy(false);
    }
  }

  function toggleSymbol(symbol: TickerSymbol) {
    setEntries((current) => {
      const held = (entry: Entry) => entry.item.kind === "symbol" && entry.item.key === symbol.key;
      if (current.some(held)) return current.filter((entry) => !held(entry));
      if (current.filter((entry) => entry.item.kind === "symbol").length >= MAX_SYMBOLS) return current;
      return [...current, { uid: nextUid(), item: { kind: "symbol", ...symbol } }];
    });
  }

  function addStraddle(choice: { segment: string; underlying: string }) {
    const item: TickerItem = { kind: "straddle", ...choice, expiry: NEAREST };
    setEntries((current) =>
      current.filter((entry) => entry.item.kind === "straddle").length >= MAX_STRADDLES ||
      current.some((entry) => itemId(entry.item) === itemId(item))
        ? current
        : [...current, { uid: nextUid(), item }],
    );
  }

  function update(index: number, next: TickerItem) {
    setEntries((current) => current.map((entry, n) => (n === index ? { ...entry, item: next } : entry)));
  }

  function remove(index: number) {
    setEntries((current) => current.filter((_, n) => n !== index));
  }

  function save() {
    return run(() =>
      api<TickerSettings>("/ticker", {
        method: "PUT",
        body: {
          items: items.map((item) =>
            item.kind === "symbol" ? { ...item, label: item.label.trim() || item.key } : item,
          ),
        },
      }),
    );
  }

  return (
    <div className="db-scrim" onMouseDown={(event) => event.target === event.currentTarget && !busy && onClose()}>
      <div className="db-dialog tk-editor" role="dialog" aria-modal="true" aria-labelledby="tk-editor-title">
        <header className="tk-editor-head">
          <div>
            <h2 id="tk-editor-title">Price strip</h2>
            <p className="db-muted">Live prices across the top of the Dashboard, left to right in this order.</p>
          </div>
          <button type="button" className="icon-button" aria-label="Close" onClick={onClose} disabled={busy}>
            <CloseIcon size={16} />
          </button>
        </header>

        <section className="tk-part" aria-labelledby="tk-editor-items">
          <div className="tk-part-head">
            <h3 id="tk-editor-items">
              In the strip <span className="tk-count">{items.length}</span>
            </h3>
            <span className="tk-add-group">
              <SymbolPicker universe={universe} chosen={symbols} onToggle={toggleSymbol} />
              <UnderlyingChooser
                universe={universe}
                className="button button-secondary button-sm tkp-add"
                label="Add straddle"
                onPick={addStraddle}
              />
            </span>
          </div>
          {items.length === 0 ? (
            <p className="tk-empty">
              Nothing yet. Add indices, stocks, futures, crypto or the ATM straddle of anything whose options stream.
            </p>
          ) : (
            <ul className="tk-list" ref={list} data-dragging={drag ? true : undefined}>
              {entries.map(({ uid: key, item }, index) => {
                const name = item.kind === "symbol" ? item.label || item.key : `the ${item.underlying} straddle`;
                const dragged = drag?.index === index;
                const rowProps = {
                  className: "tk-row",
                  "data-dragged": dragged || undefined,
                  style: dragged ? { transform: `translateY(${drag?.shift ?? 0}px)` } : undefined,
                };
                const handle = (
                  <DragHandle index={index} count={entries.length} name={name} dragging={dragging} onMove={reorder} />
                );
                const removeButton = (
                  <button
                    type="button"
                    className="icon-button"
                    aria-label={`Remove ${name}`}
                    onClick={() => remove(index)}
                  >
                    <CloseIcon size={14} />
                  </button>
                );
                if (item.kind === "symbol") {
                  const known = streamed.get(item.key);
                  return (
                    <li key={key} {...rowProps}>
                      {handle}
                      <span className="tk-row-main">
                        <input
                          className="tk-name"
                          aria-label={`Name shown for ${item.key}`}
                          value={item.label}
                          maxLength={40}
                          onChange={(event) => update(index, { ...item, label: event.target.value })}
                        />
                        <span className="tk-meta">
                          {known
                            ? `${known.symbol} · ${segmentName(known.segment)} ${kindName(known.type, known.segment).toLowerCase()}`
                            : item.key}
                        </span>
                      </span>
                      <span
                        className="tk-state"
                        data-on={known ? true : undefined}
                        title={
                          known
                            ? "Streaming now"
                            : "Not in today's stream: no price until a stream selection includes it"
                        }
                      >
                        {universe ? (known ? "Live" : "Not streamed") : ""}
                      </span>
                      {removeButton}
                    </li>
                  );
                }
                const expiries = expiriesOf(universe, item.segment, item.underlying);
                const strikes = (
                  item.expiry === NEAREST ? expiries[0] : expiries.find((row) => row.expiry === item.expiry)
                )?.strikes;
                return (
                  <li key={key} {...rowProps} data-kind="straddle">
                    {handle}
                    <span className="tk-row-main">
                      <span className="tk-row-title">
                        <UnderlyingChooser
                          universe={universe}
                          value={item}
                          className="tk-underlying"
                          label={item.underlying}
                          onPick={(choice) => update(index, { kind: "straddle", ...choice, expiry: NEAREST })}
                        />
                        <span className="tk-kind">ATM straddle</span>
                      </span>
                      <span className="tk-meta">
                        {segmentName(item.segment)} options
                        {universe ? (strikes ? ` · ${strikes} strikes streaming` : " · not streaming") : ""}
                      </span>
                    </span>
                    <ExpirySelect
                      universe={universe}
                      value={item}
                      label={`Expiry for ${item.underlying}`}
                      onChange={(expiry) => update(index, { ...item, expiry })}
                    />
                    {removeButton}
                  </li>
                );
              })}
            </ul>
          )}
          <p className="tk-note db-muted">
            {symbols.length} of {MAX_SYMBOLS} symbols · {straddleCount} of {MAX_STRADDLES} straddles
          </p>
        </section>

        {error && (
          <p className="db-dialog-error" role="alert">
            {error}
          </p>
        )}
        <footer className="tk-editor-actions">
          <button
            type="button"
            className="tk-reset"
            disabled={busy}
            onClick={() => run(() => api<TickerSettings>("/ticker", { method: "DELETE" }))}
          >
            Reset to defaults
          </button>
          <span className="tk-editor-end">
            <button type="button" className="button button-secondary button-sm" disabled={busy} onClick={onClose}>
              Cancel
            </button>
            <button type="button" className="button button-sm" disabled={busy} onClick={save}>
              {busy ? "Saving…" : "Save"}
            </button>
          </span>
        </footer>
      </div>
    </div>
  );
}

export function TickerStrip() {
  const settings = useApi<TickerSettings>("/ticker");
  const [editing, setEditing] = useState(false);
  const [chart, setChart] = useState<TickerStraddle | null>(null);
  const [universe, setUniverse] = useState<Universe | undefined>(undefined);
  const items = useMemo(() => settings.data?.items ?? [], [settings.data]);
  const keys = useMemo(() => items.flatMap((item) => (item.kind === "symbol" ? [item.key] : [])), [items]);
  const straddles = useMemo(
    () =>
      items.flatMap((item) =>
        item.kind === "straddle" ? [{ segment: item.segment, underlying: item.underlying, expiry: item.expiry }] : [],
      ),
    [items],
  );
  const ticker = useTicker(keys, straddles);

  function loadUniverse() {
    api<Universe>("/ticker/universe").then(setUniverse, () => undefined);
  }

  const failed = settings.error !== undefined && settings.data === undefined;
  const reload = settings.reload;
  useEffect(() => {
    if (!failed) return;
    const timer = window.setTimeout(reload, RETRY_SETTINGS_MS);
    return () => window.clearTimeout(timer);
  }, [failed, reload]);

  const empty = settings.data && items.length === 0;
  return (
    <section className="tk" aria-label="Live prices">
      {!(ticker.live && ticker.connected) && (
        <span className="tk-live" title={ticker.live ? "The message bus isn't connected" : "Connecting…"}>
          <span className="db-dot" />
        </span>
      )}
      <ul className="tk-strip">
        {failed ? (
          <li className="tk-item tk-failed">
            <span className="db-muted">Couldn&apos;t load the price strip. Retrying…</span>
            <button type="button" className="tk-retry" onClick={reload}>
              Retry now
            </button>
          </li>
        ) : (
          !settings.data && <li className="tk-item db-muted">Loading prices…</li>
        )}
        {empty && <li className="tk-item db-muted">Nothing in the strip. Edit it to add symbols.</li>}
        {items.map((item) =>
          item.kind === "symbol" ? (
            <SymbolTile key={itemId(item)} symbol={item} quote={ticker.symbols[item.key]} />
          ) : (
            <StraddleTile
              key={itemId(item)}
              spec={item}
              quote={ticker.straddles[straddleId(item)]}
              onOpen={() => {
                loadUniverse();
                setChart({ segment: item.segment, underlying: item.underlying, expiry: item.expiry });
              }}
            />
          ),
        )}
      </ul>
      {settings.data && (
        <button
          type="button"
          className="tk-edit"
          title="Edit the price strip"
          aria-label="Edit the price strip"
          onClick={() => {
            loadUniverse();
            setEditing(true);
          }}
        >
          <PencilIcon size={14} />
          <span className="tk-edit-label">Edit</span>
        </button>
      )}
      {editing && settings.data && (
        <TickerEditor
          settings={settings.data}
          universe={universe}
          onClose={() => setEditing(false)}
          onSaved={(next) => settings.setData(next)}
        />
      )}
      {chart && <StraddleChart initial={chart} universe={universe} onClose={() => setChart(null)} />}
    </section>
  );
}
