"use client";

import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";

import { api } from "@/lib/api";
import { NEAREST, expiryLabel, type TickerStraddle, type TickerSymbol } from "@/lib/ticker";

import { Floating } from "./floating";
import { CheckIcon, ChevronIcon, SearchIcon } from "./icons";

export type UniverseSymbol = {
  key: string;
  symbol: string;
  label: string;
  name: string;
  type: string;
  segment: string;
  expiry: string | null;
  group: string;
};

export type UniverseStraddle = {
  segment: string;
  underlying: string;
  expiries: { expiry: string; strikes: number }[];
};

export type Universe = { day: string | null; symbols: UniverseSymbol[]; straddles: UniverseStraddle[] };

type FoundSymbol = Omit<UniverseSymbol, "group"> & { streamed: boolean };

export type PickOption = {
  id: string;
  name: string;
  detail?: string;
  tag?: string;
  selected?: boolean;
  title?: string;
};

export type PickGroup = { title: string; options: PickOption[] };

const SEGMENT_NAMES: Record<string, string> = {
  NSE_INDEX: "NSE",
  BSE_INDEX: "BSE",
  MCX_INDEX: "MCX",
  NSE_EQ: "NSE",
  BSE_EQ: "BSE",
  NSE_FO: "NSE",
  BSE_FO: "BSE",
  MCX_FO: "MCX",
  DELTA_FO: "Delta",
  DELTA_INDEX: "Delta",
};

export function segmentName(segment: string): string {
  return SEGMENT_NAMES[segment] ?? segment;
}

const TYPE_NAMES: Record<string, string> = {
  INDEX: "Index",
  EQ: "Stock",
  FUT: "Future",
  CE: "Call",
  PE: "Put",
};

export function kindName(type: string, segment: string): string {
  if (segment === "DELTA_FO" && type === "FUT") return "Perpetual";
  return TYPE_NAMES[type] ?? type;
}

export function PickerPanel({
  label,
  name,
  icon,
  className,
  placeholder,
  searchable = true,
  groups,
  loading,
  empty,
  onQuery,
  onPick,
}: {
  label: ReactNode;
  /** What the button picks, read out before its current value. */
  name?: string;
  icon?: ReactNode;
  className: string;
  placeholder: string;
  /** Off for a list short enough to read at a glance. */
  searchable?: boolean;
  groups: (query: string) => PickGroup[];
  loading?: boolean;
  empty: string;
  onQuery?: (query: string) => void;
  onPick: (id: string) => boolean | void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const button = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const listId = useId();

  const shown = groups(query);
  const flat = shown.flatMap((group) => group.options);

  useEffect(() => {
    if (!open) return;
    function away(event: PointerEvent) {
      const target = event.target as Node;
      if (!button.current?.contains(target) && !panel.current?.contains(target)) setOpen(false);
    }
    document.addEventListener("pointerdown", away);
    return () => document.removeEventListener("pointerdown", away);
  }, [open]);

  function close() {
    setOpen(false);
    button.current?.focus();
  }

  function pick(option: PickOption | undefined) {
    if (!option) return;
    if (onPick(option.id) !== false) close();
  }

  function move(to: number) {
    const index = Math.max(0, Math.min(to, flat.length - 1));
    setActive(index);
    document.getElementById(`${listId}-${index}`)?.scrollIntoView({ block: "nearest" });
  }

  function onKey(event: KeyboardEvent) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      move(active + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      move(active - 1);
    } else if (event.key === "Tab") {
      close();
    } else if (event.key === "Enter" || (event.key === " " && !searchable)) {
      event.preventDefault();
      pick(flat[active]);
    } else if (event.key === "Escape") {
      event.stopPropagation();
      close();
    }
  }

  return (
    <>
      <button
        type="button"
        ref={button}
        className={className}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={name && typeof label === "string" ? `${name}: ${label}` : undefined}
        onClick={() => {
          setQuery("");
          onQuery?.("");
          const options = searchable ? [] : groups("").flatMap((group) => group.options);
          setActive(Math.max(0, options.findIndex((option) => option.selected)));
          setOpen((value) => !value);
        }}
      >
        {icon}
        <span className="tkp-button-label">{label}</span>
        <ChevronIcon size={14} />
      </button>
      {open && (
        <Floating anchor={button} panel={panel} placement="below-start" initialFocus={searchable ? search : list}>
          {(style) => (
            <div className="und-panel tkp-panel" ref={panel} style={style} onKeyDown={onKey}>
              {searchable && (
                <label className="tkp-search">
                  <SearchIcon size={14} />
                  <input
                    ref={search}
                    value={query}
                    placeholder={placeholder}
                    aria-label={placeholder}
                    aria-controls={listId}
                    aria-activedescendant={flat[active] ? `${listId}-${active}` : undefined}
                    onChange={(event) => {
                      setQuery(event.target.value);
                      onQuery?.(event.target.value);
                      setActive(0);
                    }}
                  />
                </label>
              )}
              <div
                className="und-list"
                role="listbox"
                id={listId}
                ref={list}
                tabIndex={-1}
                aria-label={name}
                aria-activedescendant={!searchable && flat[active] ? `${listId}-${active}` : undefined}
              >
                {loading && flat.length === 0 && <p className="und-empty">Loading…</p>}
                {!loading && flat.length === 0 && <p className="und-empty">{empty}</p>}
                {shown.map((group) => {
                  if (group.options.length === 0) return null;
                  return (
                    <div key={group.title} role="group" aria-label={group.title || undefined}>
                      {group.title && <p className="und-group">{group.title}</p>}
                      {group.options.map((option) => {
                        const index = flat.indexOf(option);
                        return (
                          <div
                            key={option.id}
                            id={`${listId}-${index}`}
                            role="option"
                            aria-selected={option.selected || false}
                            title={option.title}
                            className="und-option tkp-option"
                            data-active={index === active || undefined}
                            onMouseEnter={() => setActive(index)}
                            onClick={() => pick(option)}
                          >
                            <span className="und-name">{option.name}</span>
                            {option.tag && <span className="tkp-tag">{option.tag}</span>}
                            {option.detail && <span className="und-detail">{option.detail}</span>}
                            {option.selected && <CheckIcon size={13} className="und-check" />}
                          </div>
                        );
                      })}
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </Floating>
      )}
    </>
  );
}

export function matches(text: string, query: string): boolean {
  const words = query.trim().toUpperCase().split(/\s+/).filter(Boolean);
  const upper = text.toUpperCase();
  return words.every((word) => upper.includes(word));
}

function detailOf(item: { type: string; segment: string; expiry: string | null }): string {
  const parts = [segmentName(item.segment), kindName(item.type, item.segment)];
  if (item.expiry) parts.push(expiryLabel(item.expiry));
  return parts.join(" · ");
}

function useSearch(query: string): { results: FoundSymbol[]; loading: boolean } {
  const [state, setState] = useState<{ query: string; results: FoundSymbol[] }>({ query: "", results: [] });
  const text = query.trim();
  useEffect(() => {
    if (text.length < 2) return;
    let active = true;
    const timer = window.setTimeout(() => {
      api<{ results: FoundSymbol[] }>(`/ticker/search?q=${encodeURIComponent(text)}`).then(
        (data) => active && setState({ query: text, results: data.results }),
        () => active && setState({ query: text, results: [] }),
      );
    }, 220);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [text]);
  return {
    results: text.length < 2 || state.query !== text ? [] : state.results,
    loading: text.length >= 2 && state.query !== text,
  };
}

export function SymbolPicker({
  universe,
  chosen,
  onToggle,
}: {
  universe: Universe | undefined;
  chosen: TickerSymbol[];
  onToggle: (symbol: TickerSymbol) => void;
}) {
  const [query, setQuery] = useState("");
  const remote = useSearch(query);
  const taken = useMemo(() => new Set(chosen.map((symbol) => symbol.key)), [chosen]);
  const byKey = useMemo(() => new Map((universe?.symbols ?? []).map((item) => [item.key, item])), [universe]);
  const lookup = useMemo(() => new Map(remote.results.map((item) => [item.key, item])), [remote.results]);

  function groups(text: string): PickGroup[] {
    const streamed = (universe?.symbols ?? []).filter(
      (item) => !text.trim() || matches(`${item.symbol} ${item.name} ${item.key}`, text),
    );
    const order = ["Indices", "Stocks and ETFs", "Futures", "Crypto"];
    const out: PickGroup[] = order.map((title) => ({
      title: title === "Indices" ? "Indices streaming" : `${title} streaming`,
      options: streamed
        .filter((item) => item.group === title)
        .slice(0, text.trim() ? 40 : 60)
        .map((item) => ({
          id: item.key,
          name: item.label,
          detail: detailOf(item),
          selected: taken.has(item.key),
          title: `${item.symbol} · ${item.key}`,
        })),
    }));
    const others = remote.results.filter((item) => !byKey.has(item.key));
    out.push({
      title: "Other instruments",
      options: others.map((item) => ({
        id: item.key,
        name: item.label,
        detail: detailOf(item),
        tag: item.streamed ? undefined : "not streamed",
        selected: taken.has(item.key),
        title: item.streamed
          ? `${item.symbol} · ${item.key}`
          : `${item.symbol} isn't in today's stream. Add it to a selection on the Data streaming page to see its price.`,
      })),
    });
    return out;
  }

  return (
    <PickerPanel
      className="button button-secondary button-sm tkp-add"
      label="Add symbol"
      placeholder="Search NIFTY, BANKNIFTY, RELIANCE, GOLD, BTC…"
      groups={groups}
      loading={!universe || remote.loading}
      empty={query.trim().length >= 2 ? "Nothing matches." : "Nothing is streaming yet."}
      onQuery={setQuery}
      onPick={(id) => {
        const item = byKey.get(id) ?? lookup.get(id);
        if (item) onToggle({ key: item.key, label: item.label });
        return false;
      }}
    />
  );
}

export function UnderlyingChooser({
  universe,
  value,
  label,
  className,
  onPick,
}: {
  universe: Universe | undefined;
  value?: { segment: string; underlying: string };
  label: ReactNode;
  className: string;
  onPick: (choice: { segment: string; underlying: string }) => void;
}) {
  const rows = universe?.straddles ?? [];
  function groups(text: string): PickGroup[] {
    const shown = rows.filter((row) => !text.trim() || matches(row.underlying, text));
    const option = (row: UniverseStraddle): PickOption => ({
      id: `${row.segment}|${row.underlying}`,
      name: row.underlying,
      detail: `${segmentName(row.segment)} · ${row.expiries.length} ${row.expiries.length === 1 ? "expiry" : "expiries"} · ${
        row.expiries[0]?.strikes ?? 0
      } strikes`,
      selected: value?.segment === row.segment && value.underlying === row.underlying,
    });
    const indices = new Set(["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX"]);
    return [
      { title: "Indices", options: shown.filter((row) => indices.has(row.underlying)).map(option) },
      {
        title: "Stocks",
        options: shown.filter((row) => row.segment === "NSE_FO" && !indices.has(row.underlying)).map(option),
      },
      { title: "Commodities", options: shown.filter((row) => row.segment === "MCX_FO").map(option) },
      { title: "Crypto", options: shown.filter((row) => row.segment === "DELTA_FO").map(option) },
      {
        title: "Other",
        options: shown.filter((row) => row.segment === "BSE_FO" && !indices.has(row.underlying)).map(option),
      },
    ];
  }
  return (
    <PickerPanel
      className={className}
      label={label}
      placeholder="Search an underlying"
      groups={groups}
      loading={!universe}
      empty="No underlying has both calls and puts streaming. Add options in Data streaming."
      onPick={(id) => {
        const [segment, underlying] = id.split("|");
        onPick({ segment, underlying });
      }}
    />
  );
}

export function expiriesOf(universe: Universe | undefined, segment: string, underlying: string) {
  return universe?.straddles.find((row) => row.segment === segment && row.underlying === underlying)?.expiries ?? [];
}

export function ExpirySelect({
  universe,
  value,
  onChange,
  label,
}: {
  universe: Universe | undefined;
  value: TickerStraddle;
  onChange: (expiry: string) => void;
  label: string;
}) {
  const expiries = expiriesOf(universe, value.segment, value.underlying);
  const nearest = expiries[0]?.expiry;
  const choices = expiries.map((row) => row.expiry);
  if (value.expiry !== NEAREST && !choices.includes(value.expiry)) choices.unshift(value.expiry);
  return (
    <select
      className="tk-select"
      aria-label={label}
      value={value.expiry}
      onChange={(event) => onChange(event.target.value)}
    >
      <option value={NEAREST}>{nearest ? `Nearest (${expiryLabel(nearest)})` : "Nearest expiry"}</option>
      {choices.map((expiry) => (
        <option key={expiry} value={expiry}>
          {expiryLabel(expiry)}
        </option>
      ))}
    </select>
  );
}
