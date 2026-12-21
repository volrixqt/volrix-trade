"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";

import { useApi } from "@/lib/use-api";

import { Floating } from "./floating";

type Underlying = {
  name: string;
  segment: string;
  exchange: string;
  types: string[];
  lot_size: number | null;
  underlying_key: string | null;
};

export type UnderlyingChoice = { symbol: string; segment: string };

type Option = UnderlyingChoice & { group: string; detail: string };

const GROUPS = ["Indices", "Stocks", "Commodities"] as const;
const INDEX_SEGMENT = "";

function options(rows: Underlying[]): Option[] {
  const seen = new Set<string>();
  const out: Option[] = [];
  const sorted = [...rows].sort((a, b) => a.name.localeCompare(b.name));
  for (const row of sorted) {
    const index = (row.underlying_key ?? "").includes("_INDEX");
    if (row.segment === "MCX_FO") {
      out.push({ symbol: row.name, segment: "MCX_FO", group: "Commodities", detail: lotText(row) });
      continue;
    }
    if (index) {
      if (seen.has(`i:${row.name}`)) continue;
      seen.add(`i:${row.name}`);
      out.push({ symbol: row.name, segment: INDEX_SEGMENT, group: "Indices", detail: `${row.exchange} · ${lotText(row)}` });
      continue;
    }
    if (row.segment !== "NSE_FO" || seen.has(`s:${row.name}`)) continue;
    seen.add(`s:${row.name}`);
    out.push({ symbol: row.name, segment: "NSE_FO", group: "Stocks", detail: lotText(row) });
  }
  return out;
}

function lotText(row: Underlying): string {
  return row.lot_size ? `lot ${row.lot_size.toLocaleString("en-IN")}` : "F&O";
}

export function UnderlyingPicker({
  id,
  values,
  multiple = false,
  invalid,
  onChange,
}: {
  id: string;
  values: string[];
  multiple?: boolean;
  invalid?: boolean;
  onChange: (picked: UnderlyingChoice[]) => void;
}) {
  const data = useApi<{ results: Underlying[] }>("/instruments/underlyings?limit=5000");
  const all = useMemo(() => options(data.data?.results ?? []), [data.data]);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const button = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const listId = useId();

  const known = new Map(all.map((option) => [option.symbol, option]));
  const unknown = values.filter((value) => value && all.length > 0 && !known.has(value));
  const shown = useMemo(() => {
    const text = query.trim().toUpperCase();
    return text ? all.filter((option) => option.symbol.includes(text)) : all;
  }, [all, query]);

  useEffect(() => {
    if (!open) return;
    search.current?.focus();
    function away(event: PointerEvent) {
      const target = event.target as Node;
      if (!button.current?.contains(target) && !panel.current?.contains(target)) setOpen(false);
    }
    document.addEventListener("pointerdown", away);
    return () => document.removeEventListener("pointerdown", away);
  }, [open]);

  function choose(option: Option) {
    if (!multiple) {
      onChange([{ symbol: option.symbol, segment: option.segment }]);
      setOpen(false);
      button.current?.focus();
      return;
    }
    const picked = values.includes(option.symbol)
      ? values.filter((value) => value !== option.symbol)
      : [...values, option.symbol];
    onChange(picked.map((symbol) => ({ symbol, segment: known.get(symbol)?.segment ?? INDEX_SEGMENT })));
  }

  function onKey(event: React.KeyboardEvent) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActive((index) => Math.min(index + 1, shown.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive((index) => Math.max(index - 1, 0));
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (shown[active]) choose(shown[active]);
    } else if (event.key === "Escape") {
      setOpen(false);
      button.current?.focus();
    }
  }

  const label = values.length === 0 ? "Choose an underlying" : values.join(", ");
  return (
    <div className="und-picker">
      <button
        type="button"
        id={id}
        ref={button}
        className="und-button"
        aria-haspopup="listbox"
        aria-expanded={open}
        data-invalid={invalid || unknown.length > 0 || undefined}
        data-empty={values.length === 0 || undefined}
        onClick={() => {
          setQuery("");
          setActive(0);
          setOpen((value) => !value);
        }}
      >
        <span className="und-value">{label}</span>
        <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
          <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        </svg>
      </button>
      {unknown.length > 0 && (
        <p className="field-error">{`${unknown.join(", ")} isn't in today's instrument lists; choose one from the list.`}</p>
      )}
      {open && (
        <Floating anchor={button} panel={panel} placement="below-start">
          {(style) => (
            <div className="und-panel" ref={panel} style={style}>
              <input
                ref={search}
                className="und-search"
                value={query}
                placeholder="Search NIFTY, RELIANCE, CRUDEOIL…"
                aria-controls={listId}
                aria-activedescendant={shown[active] ? `${listId}-${active}` : undefined}
                onChange={(event) => {
                  setQuery(event.target.value);
                  setActive(0);
                }}
                onKeyDown={onKey}
              />
              <div className="und-list" role="listbox" id={listId} aria-multiselectable={multiple || undefined}>
                {data.loading && all.length === 0 && <p className="und-empty">Loading today&apos;s lists…</p>}
                {!data.loading && shown.length === 0 && <p className="und-empty">No underlying matches.</p>}
                {GROUPS.map((group) => {
                  const rows = shown.filter((option) => option.group === group);
                  if (rows.length === 0) return null;
                  return (
                    <div key={group} role="group" aria-label={group}>
                      <p className="und-group">{group}</p>
                      {rows.map((option) => {
                        const index = shown.indexOf(option);
                        const selected = values.includes(option.symbol);
                        return (
                          <div
                            key={`${option.group}:${option.symbol}`}
                            id={`${listId}-${index}`}
                            role="option"
                            aria-selected={selected}
                            className="und-option"
                            data-active={index === active || undefined}
                            onMouseEnter={() => setActive(index)}
                            onClick={() => choose(option)}
                          >
                            <span className="und-name">{option.symbol}</span>
                            <span className="und-detail">{option.detail}</span>
                            {selected && <span className="und-check" aria-hidden="true">✓</span>}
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
    </div>
  );
}
