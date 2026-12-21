"use client";

import Link from "next/link";
import { useEffect, useId, useMemo, useRef, useState } from "react";

import {
  ApiError,
  api,
  type ExpiryRule,
  type InstrumentStatus,
  type StreamCatalog,
  type StreamKind,
  type StreamPreview,
  type StreamSelection,
  type StreamSelectionInput,
  type Broker,
} from "@/lib/api";
import { formatCount, formatDate } from "@/lib/format";
import { useApi } from "@/lib/use-api";

import { BrokerMark } from "./broker-mark";
import { FormAlert } from "./form-alert";
import { Button, Skeleton } from "./ui";

export type Group = "index" | "stock" | "commodity" | "crypto";
export type Market = { name: string; label: string; exchange: string; group: Group; weekly?: boolean };
export type Pick = { on: boolean; near: number; weekly: number; monthly: number; future: boolean; strikes: number };
export type Stocks = { names: string[]; all: boolean };
type SourceMarket = "indian" | "crypto";
type Source = { accounts: number[] | null; backup: number | null; hot: boolean };
type Sources = Record<SourceMarket, Source>;

const NO_SOURCE: Source = { accounts: null, backup: null, hot: true };

export const STOCKS = "STOCKS";

export const MARKETS: Market[] = [
  { name: "NIFTY", label: "Nifty 50", exchange: "NSE", group: "index", weekly: true },
  { name: "SENSEX", label: "Sensex", exchange: "BSE", group: "index", weekly: true },
  { name: "BANKNIFTY", label: "Bank Nifty", exchange: "NSE", group: "index" },
  { name: "FINNIFTY", label: "Fin Nifty", exchange: "NSE", group: "index" },
  { name: "MIDCPNIFTY", label: "Midcap Nifty", exchange: "NSE", group: "index" },
  { name: "NIFTYNXT50", label: "Nifty Next 50", exchange: "NSE", group: "index" },
  { name: "BANKEX", label: "Bankex", exchange: "BSE", group: "index" },
  { name: STOCKS, label: "F&O stocks", exchange: "NSE", group: "stock" },
  { name: "CRUDEOIL", label: "Crude oil", exchange: "MCX", group: "commodity" },
  { name: "CRUDEOILM", label: "Crude oil mini", exchange: "MCX", group: "commodity" },
  { name: "NATURALGAS", label: "Natural gas", exchange: "MCX", group: "commodity" },
  { name: "NATGASMINI", label: "Natural gas mini", exchange: "MCX", group: "commodity" },
  { name: "GOLD", label: "Gold", exchange: "MCX", group: "commodity" },
  { name: "GOLDM", label: "Gold mini", exchange: "MCX", group: "commodity" },
  { name: "SILVER", label: "Silver", exchange: "MCX", group: "commodity" },
  { name: "SILVERM", label: "Silver mini", exchange: "MCX", group: "commodity" },
  { name: "BTC", label: "Bitcoin", exchange: "Delta", group: "crypto" },
  { name: "ETH", label: "Ether", exchange: "Delta", group: "crypto" },
];

export const GROUPS: { group: Group; title: string; kind: StreamKind; future: string; futureTitle: string }[] = [
  { group: "index", title: "Indices", kind: "index_options", future: "FUT", futureTitle: "Nearest future" },
  { group: "stock", title: "Stock F&O", kind: "stock_fo", future: "FUT", futureTitle: "Nearest future" },
  { group: "commodity", title: "Commodities", kind: "commodities", future: "FUT", futureTitle: "Nearest future" },
  { group: "crypto", title: "Crypto", kind: "delta_crypto", future: "PERP", futureTitle: "The perpetual future" },
];

export const STRIKES = [0, 10, 20, 30, 50];

export const KIND_GROUP: Partial<Record<StreamKind, Group>> = {
  index_options: "index",
  index_futures: "index",
  stock_fo: "stock",
  commodities: "commodity",
  delta_crypto: "crypto",
};
export const NEAR_MAX = 4;
export const MONTHLY_MAX = 3;
export const DAILY_MAX = 3;
export const DELTA_WEEKLY_MAX = 2;

function initialPick(market: Market, hasDelta: boolean): Pick {
  if (market.group === "crypto") return { on: hasDelta, near: 2, weekly: 0, monthly: 0, future: true, strikes: 0 };
  if (market.weekly) return { on: true, near: 3, weekly: 0, monthly: 2, future: true, strikes: 0 };
  return { on: false, near: 0, weekly: 0, monthly: 2, future: true, strikes: 0 };
}

export function streamAccounts(catalog: StreamCatalog, crypto: boolean): number[] {
  return catalog.accounts
    .filter((account) => (account.broker === "delta") === crypto)
    .sort((a, b) => Number(b.logged_in) - Number(a.logged_in) || a.id - b.id)
    .map((account) => account.id);
}

export function optionRule(market: Market, pick: Pick): ExpiryRule {
  if (market.group === "crypto") {
    if (pick.weekly + pick.monthly === 0) return { rule: "nearest", count: Math.max(1, pick.near) };
    return { rule: "nearest_and_monthly", count: pick.near, weekly: pick.weekly, monthly: pick.monthly };
  }
  if (market.weekly && pick.near > 0) return { rule: "nearest_and_monthly", count: pick.near, monthly: pick.monthly };
  return { rule: "monthly", count: Math.max(1, pick.monthly) };
}

export function hasOptions(market: Market, pick: Pick): boolean {
  if (market.group === "crypto") return pick.near + pick.weekly + pick.monthly > 0;
  return (market.weekly ? pick.near : 0) + pick.monthly > 0;
}

function sourceAccounts(catalog: StreamCatalog, crypto: boolean, source: Source): number[] {
  const all = streamAccounts(catalog, crypto);
  const chosen = source.accounts ? source.accounts.filter((id) => all.includes(id)) : all.slice(0, 1);
  const primaries = chosen.filter((id) => id !== source.backup);
  return primaries.length > 0 ? primaries : all.filter((id) => id !== source.backup).slice(0, 1);
}

function buildDrafts(
  picks: Record<string, Pick>,
  stocks: Stocks,
  supported: string[],
  catalog: StreamCatalog,
  sources: Sources,
): StreamSelectionInput[] {
  const groups = new Map<string, StreamSelectionInput>();
  for (const market of MARKETS) {
    const pick = picks[market.name];
    const crypto = market.group === "crypto";
    const source = sources[crypto ? "crypto" : "indian"];
    const accounts = sourceAccounts(catalog, crypto, source);
    const backup =
      source.backup !== null && streamAccounts(catalog, crypto).includes(source.backup) ? source.backup : null;
    if (!pick?.on || accounts.length === 0) continue;
    const stock = market.group === "stock";
    if (stock && (stocks.all ? supported.length === 0 : stocks.names.length === 0)) continue;
    const options = hasOptions(market, pick);
    if (!options && !pick.future) continue;
    const group = GROUPS.find((item) => item.group === market.group)!;
    const kind: StreamKind = group.kind === "index_options" && !options ? "index_futures" : group.kind;
    const option_expiry = optionRule(market, pick);
    const key = JSON.stringify([kind, options && option_expiry, pick.future, options && pick.strikes]);
    const found = stock ? undefined : groups.get(key);
    if (found) {
      found.underlyings.push(market.name);
      continue;
    }
    groups.set(key, {
      name: "",
      kind,
      enabled: true,
      underlyings: stock ? (stocks.all ? [...supported] : [...stocks.names]) : [market.name],
      all_underlyings: false,
      universes: [],
      include_options: options,
      option_expiry,
      include_futures: pick.future,
      future_expiry: { rule: "nearest", count: 1 },
      strikes: pick.strikes || 20,
      all_strikes: options && pick.strikes === 0,
      include_underlying: true,
      accounts,
      backup_account_id: backup,
      hot_backup: backup !== null && source.hot,
    });
  }
  return [...groups.values()];
}

type Covered = { id: number; name: string };

function marketKind(market: Market): StreamKind {
  return GROUPS.find((item) => item.group === market.group)!.kind;
}

function coveredBy(selections: StreamSelection[], market: Market): Covered | null {
  const kind = marketKind(market);
  const found = selections.find(
    (selection) =>
      selection.kind === kind && (market.name === STOCKS || selection.underlyings.includes(market.name)),
  );
  return found ? { id: found.id, name: found.name } : null;
}

function stockCoveredBy(selections: StreamSelection[], name: string): (Covered & { has: boolean }) | null {
  const stock = selections.filter((selection) => selection.kind === "stock_fo");
  const found =
    stock.find((selection) => selection.all_underlyings || selection.underlyings.includes(name)) ?? stock[0];
  if (!found) return null;
  return { id: found.id, name: found.name, has: found.all_underlyings || found.underlyings.includes(name) };
}

function draftTitle(draft: StreamSelectionInput): string {
  const names = draft.underlyings.slice(0, 3).join(", ");
  return draft.underlyings.length > 3 ? `${names} +${draft.underlyings.length - 3}` : names;
}

function needsRefresh(status: InstrumentStatus): boolean {
  if (status.running) return false;
  if (status.current_date !== status.today) return true;
  return status.sources.some((source) => source.has_account && !source.up_to_date && !source.last_error);
}

export function useInstrumentDownload() {
  const [status, setStatus] = useState<InstrumentStatus | undefined>();
  const [error, setError] = useState<string | null>(null);
  const started = useRef(false);
  const [round, setRound] = useState(0);

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    async function tick() {
      try {
        let latest = await api<InstrumentStatus>("/instruments/status");
        if (!started.current && needsRefresh(latest)) {
          started.current = true;
          try {
            latest = await api<InstrumentStatus>("/instruments/refresh", { body: {} });
          } catch (reason) {
            if (!(reason instanceof ApiError && reason.status === 409)) throw reason;
          }
        }
        if (!active) return;
        setStatus(latest);
        setError(null);
        if (latest.running || needsRefresh(latest)) timer = window.setTimeout(tick, latest.running ? 3000 : 8000);
      } catch (reason) {
        if (!active) return;
        setError(reason instanceof ApiError ? reason.message : "Couldn't check the instrument lists.");
        timer = window.setTimeout(tick, 10000);
      }
    }
    void tick();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [round]);

  return {
    status,
    error,
    check: () => {
      started.current = false;
      setRound((value) => value + 1);
    },
  };
}

function InstrumentLine({ status, error }: { status: InstrumentStatus | undefined; error: string | null }) {
  if (error) return <p className="data-line text-danger">{error}</p>;
  if (!status) return <p className="data-line muted">Checking the instrument lists…</p>;
  if (status.running) {
    const names = status.sources
      .filter((source) => status.running_sources.includes(source.source))
      .map((source) => source.name);
    return (
      <p className="data-line" aria-live="polite">
        <span className="spinner" aria-hidden="true" />
        Downloading today&apos;s instrument lists{names.length > 0 && <> from {names.join(", ")}</>}…
      </p>
    );
  }
  const failed = status.sources.filter((source) => source.has_account && source.last_error && !source.up_to_date);
  return (
    <p className="data-line" aria-live="polite">
      <span className="data-dot" aria-hidden="true" data-tone={status.current_date ? "ok" : "bad"} />
      {status.current_date ? (
        <>
          Instrument lists ready for {formatDate(status.current_date)}
          {status.instrument_count !== null && <> · {formatCount(status.instrument_count)} contracts</>}
          {failed.length > 0 && <span className="muted"> · {failed.map((s) => s.name).join(", ")} failed</span>}
        </>
      ) : (
        "Instrument lists aren't downloaded yet."
      )}
    </p>
  );
}

export function CountChips({
  prefix,
  max,
  value,
  onChange,
  label,
}: {
  prefix: string;
  max: number;
  value: number;
  onChange: (value: number) => void;
  label: string;
}) {
  return (
    <span className="exp-chips" role="group" aria-label={label}>
      {Array.from({ length: max }, (_, index) => index + 1).map((count) => (
        <button
          key={count}
          type="button"
          className="exp-chip"
          aria-pressed={count <= value}
          title={`${label} ${count}`}
          onClick={() => onChange(value === count ? count - 1 : count)}
        >
          {prefix}
          {count}
        </button>
      ))}
    </span>
  );
}

function MarketRow({
  market,
  pick,
  disabled,
  futureLabel,
  futureTitle,
  meta,
  count,
  onChange,
  covered,
}: {
  market: Market;
  pick: Pick;
  disabled: boolean;
  futureLabel: string;
  futureTitle: string;
  meta?: string;
  count?: number;
  onChange: (pick: Pick) => void;
  covered?: Covered & { onEdit: () => void };
}) {
  const id = `market-${market.name}`;
  const crypto = market.group === "crypto";
  const options = hasOptions(market, pick);
  const set = (change: Partial<Pick>) => onChange({ ...pick, ...change, on: true });
  if (covered) {
    return (
      <div className="market-row market-row-covered">
        <input
          id={id}
          type="checkbox"
          className="market-check"
          checked
          disabled
          aria-describedby={`${id}-covered`}
        />
        <label htmlFor={id} className="market-name">
          {market.label}
          <span className="market-meta" title={covered.name}>
            in “{covered.name}”
          </span>
        </label>
        <span className="market-covered" id={`${id}-covered`}>
          Already streaming
          <Button size="sm" variant="ghost" onClick={covered.onEdit}>
            Edit
          </Button>
        </span>
      </div>
    );
  }
  return (
    <div className="market-row" data-off={!pick.on || undefined} aria-disabled={disabled || undefined}>
      <input
        id={id}
        type="checkbox"
        className="market-check"
        checked={pick.on}
        disabled={disabled}
        onChange={(event) => onChange({ ...pick, on: event.target.checked })}
      />
      <label htmlFor={id} className="market-name">
        {market.label}
        <span className={meta ? "market-meta" : "market-meta mono"}>
          {meta ?? (count === undefined ? `${market.name} · ${market.exchange}` : market.name)}
          {count !== undefined && (
            <span className="market-count" title="Instruments this streams">
              {" "}
              · ≈{formatCount(count)}
            </span>
          )}
        </span>
      </label>
      <fieldset className="market-expiries" disabled={disabled}>
        <legend className="visually-hidden">{market.label} expiries</legend>
        {crypto ? (
          <>
            <CountChips
              prefix="D"
              max={DAILY_MAX}
              value={pick.near}
              label="Daily expiry"
              onChange={(near) => set({ near })}
            />
            <CountChips
              prefix="W"
              max={DELTA_WEEKLY_MAX}
              value={pick.weekly}
              label="Weekly expiry"
              onChange={(weekly) => set({ weekly })}
            />
            <CountChips
              prefix="M"
              max={MONTHLY_MAX}
              value={pick.monthly}
              label="Monthly expiry"
              onChange={(monthly) => set({ monthly })}
            />
          </>
        ) : (
          <>
            {market.weekly && (
              <CountChips
                prefix="W"
                max={NEAR_MAX}
                value={pick.near}
                label="Weekly expiry"
                onChange={(near) => set({ near })}
              />
            )}
            <CountChips
              prefix="M"
              max={MONTHLY_MAX}
              value={pick.monthly}
              label="Monthly expiry"
              onChange={(monthly) => set({ monthly })}
            />
          </>
        )}
        <button
          type="button"
          className="exp-chip exp-chip-future"
          aria-pressed={pick.future}
          title={futureTitle}
          onClick={() => set({ future: !pick.future })}
        >
          {futureLabel}
        </button>
      </fieldset>
      <select
        className="market-strikes"
        aria-label={`${market.label} strikes`}
        value={pick.strikes}
        disabled={disabled || !options}
        onChange={(event) => set({ strikes: Number(event.target.value) })}
      >
        {STRIKES.map((value) => (
          <option key={value} value={value}>
            {value === 0 ? "All strikes" : `ATM ±${value}`}
          </option>
        ))}
      </select>
    </div>
  );
}

type SearchChoice = { name: string; label: string; meta: string; stock: boolean };

function SymbolSearch({
  stocks,
  unsupported,
  picked,
  available,
  onPick,
  covered,
}: {
  stocks: string[];
  unsupported: string[];
  picked: (name: string, stock: boolean) => boolean;
  available: (market: Market) => boolean;
  onPick: (choice: SearchChoice) => void;
  covered?: (name: string, stock: boolean) => boolean;
}) {
  const listId = useId();
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const term = query.trim().toUpperCase();
  const markets: SearchChoice[] = MARKETS.filter(
    (market) =>
      market.name !== STOCKS &&
      available(market) &&
      (market.name.startsWith(term) ||
        market.label
          .toUpperCase()
          .split(" ")
          .some((word) => word.startsWith(term))),
  ).map((market) => ({
    name: market.name,
    label: market.label,
    meta: GROUPS.find((group) => group.group === market.group)?.title ?? "",
    stock: false,
  }));
  const stockMatches: SearchChoice[] = stocks
    .filter((name) => name.includes(term))
    .sort((a, b) => Number(!b.startsWith(term)) - Number(!a.startsWith(term)) || a.localeCompare(b))
    .map((name) => ({ name, label: name, meta: "Stock F&O", stock: true }));
  const results = term ? [...markets, ...stockMatches].slice(0, 8) : [];
  const blocked = term ? unsupported.filter((name) => name.startsWith(term)).slice(0, 3) : [];

  function choose(choice: SearchChoice) {
    onPick(choice);
    setQuery("");
  }

  return (
    <div
      className="symbol-search"
      onBlur={(event) => !event.currentTarget.contains(event.relatedTarget) && setOpen(false)}
    >
      <svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true" className="symbol-search-icon">
        <circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" strokeWidth="2" />
        <path d="m20 20-4-4" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      </svg>
      <input
        type="search"
        role="combobox"
        aria-expanded={open && term.length > 0}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-label="Search supported symbols"
        placeholder="Search symbols: NIFTY, RELIANCE, CRUDEOIL, BTC…"
        value={query}
        onFocus={() => setOpen(true)}
        onChange={(event) => {
          setQuery(event.target.value);
          setOpen(true);
        }}
        onKeyDown={(event) => {
          if (event.key === "Enter" && results[0]) {
            event.preventDefault();
            choose(results[0]);
          } else if (event.key === "Escape") {
            setQuery("");
          }
        }}
      />
      {open && term && (
        <ul id={listId} role="listbox" className="symbol-results">
          {results.map((choice) => {
            const streaming = covered?.(choice.name, choice.stock) ?? false;
            const already = !streaming && picked(choice.name, choice.stock);
            return (
              <li key={`${choice.stock}-${choice.name}`} role="option" aria-selected={already}>
                <button type="button" onClick={() => choose(choice)} disabled={already}>
                  <span className="symbol-result-name">
                    {choice.label}
                    {choice.label !== choice.name && <span className="market-meta mono"> {choice.name}</span>}
                  </span>
                  <span className="market-meta">
                    {streaming ? "Already streaming · Edit" : already ? "Added ✓" : choice.meta}
                  </span>
                </button>
              </li>
            );
          })}
          {blocked.map((name) => (
            <li key={`no-${name}`} role="option" aria-selected={false} aria-disabled="true" className="symbol-blocked">
              <span className="symbol-result-name">{name}</span>
              <span className="market-meta">Not supported on Volrix</span>
            </li>
          ))}
          {results.length === 0 && blocked.length === 0 && (
            <li className="symbol-empty">No supported symbol matches “{query.trim()}”.</li>
          )}
        </ul>
      )}
    </div>
  );
}

export function StockPicker({
  value,
  available,
  disabled,
  onChange,
}: {
  value: Stocks;
  available: string[];
  disabled: boolean;
  onChange: (value: Stocks) => void;
}) {
  const listId = useId();
  const [query, setQuery] = useState("");
  const known = new Set(available);

  function add(raw: string) {
    const name = raw.trim().toUpperCase();
    if (!known.has(name)) return false;
    if (!value.names.includes(name)) onChange({ ...value, names: [...value.names, name] });
    setQuery("");
    return true;
  }

  return (
    <div className="stock-picker" aria-disabled={disabled || undefined}>
      <label className="stock-all">
        <input
          type="checkbox"
          className="market-check"
          checked={value.all}
          disabled={disabled || available.length === 0}
          onChange={(event) => onChange({ ...value, all: event.target.checked })}
        />
        Every supported F&amp;O stock{available.length > 0 && <> ({formatCount(available.length)})</>}
      </label>
      {!value.all && (
        <div className="stock-chips">
          {value.names.map((name) => (
            <span key={name} className="stock-chip">
              {name}
              <button
                type="button"
                aria-label={`Remove ${name}`}
                onClick={() => onChange({ ...value, names: value.names.filter((item) => item !== name) })}
              >
                ×
              </button>
            </span>
          ))}
          <input
            className="stock-input"
            list={listId}
            placeholder={available.length ? "Add a stock, e.g. RELIANCE" : "Stocks load with the instrument lists"}
            aria-label="Add an F&O stock"
            value={query}
            disabled={disabled || available.length === 0}
            onChange={(event) => {
              const next = event.target.value;
              if (!add(next)) setQuery(next);
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                add(query);
              } else if (event.key === "Backspace" && !query && value.names.length > 0) {
                onChange({ ...value, names: value.names.slice(0, -1) });
              }
            }}
          />
          <datalist id={listId}>
            {available
              .filter((name) => !value.names.includes(name))
              .map((name) => (
                <option key={name} value={name} />
              ))}
          </datalist>
        </div>
      )}
    </div>
  );
}

type Overflow = { unassigned: number; crypto: boolean; indian: boolean };

function overflowOf(preview: StreamPreview | null): Overflow {
  const drafts = (preview?.selections ?? []).filter((selection) => selection.draft && selection.unassigned > 0);
  return {
    unassigned: drafts.reduce((sum, selection) => sum + selection.unassigned, 0),
    crypto: drafts.some((selection) => selection.kind === "delta_crypto"),
    indian: drafts.some((selection) => selection.kind !== "delta_crypto"),
  };
}

const MARKET_LABEL: Record<SourceMarket, string> = { indian: "NSE, BSE, MCX", crypto: "Crypto (Delta)" };

function SourcesPanel({
  catalog,
  drafts,
  sources,
  preview,
  onChange,
}: {
  catalog: StreamCatalog;
  drafts: StreamSelectionInput[];
  sources: Sources;
  preview: StreamPreview | null;
  onChange: (sources: Sources) => void;
}) {
  const markets = (["indian", "crypto"] as SourceMarket[]).filter((market) =>
    drafts.some((draft) => (draft.kind === "delta_crypto") === (market === "crypto")),
  );
  const byId = new Map(catalog.accounts.map((account) => [account.id, account]));
  const backupChecks = (preview?.selections ?? []).filter((selection) => selection.draft && selection.backup);
  return (
    <section className="connect-section" aria-labelledby="sources-title">
      <div className="connect-head">
        <h2 id="sources-title" className="connect-title">
          Stream sources
        </h2>
      </div>
      <p className="connect-help">
        The picked accounts share the symbols. A backup takes over when one of them drops; a hot backup stays subscribed
        all day, so the switch loses nothing but uses its capacity.
      </p>
      <div className="source-list">
        {markets.map((market) => {
          const crypto = market === "crypto";
          const source = sources[market];
          const eligible = streamAccounts(catalog, crypto);
          const primaries = sourceAccounts(catalog, crypto, source);
          const set = (change: Partial<Source>) => onChange({ ...sources, [market]: { ...source, ...change } });
          const check = backupChecks.find(
            (selection) => (selection.kind === "delta_crypto") === crypto && selection.backup && !selection.backup.ok,
          );
          return (
            <div key={market} className="source-row">
              <span className="source-label">{MARKET_LABEL[market]}</span>
              <span className="source-accounts" role="group" aria-label={`${MARKET_LABEL[market]}: stream from`}>
                {eligible.map((id) => {
                  const account = byId.get(id)!;
                  const on = primaries.includes(id);
                  const isBackup = source.backup === id;
                  return (
                    <button
                      key={id}
                      type="button"
                      className="source-chip"
                      aria-pressed={on}
                      disabled={isBackup || (on && primaries.length === 1)}
                      title={isBackup ? "This account is the backup" : undefined}
                      onClick={() =>
                        set({ accounts: on ? primaries.filter((item) => item !== id) : [...primaries, id] })
                      }
                    >
                      <BrokerMark broker={account.broker} size="sm" />
                      {account.label}
                      {!account.logged_in && <span className="broker-chip-flag">Not logged in</span>}
                    </button>
                  );
                })}
              </span>
              <span className="source-backup">
                <select
                  aria-label={`${MARKET_LABEL[market]}: backup account`}
                  value={source.backup ?? ""}
                  onChange={(event) => {
                    const backup = event.target.value ? Number(event.target.value) : null;
                    set({ backup, accounts: primaries.filter((id) => id !== backup) });
                  }}
                >
                  <option value="">No backup</option>
                  {eligible
                    .filter((id) => !(primaries.length === 1 && primaries[0] === id))
                    .map((id) => (
                      <option key={id} value={id}>
                        Backup: {byId.get(id)!.label}
                      </option>
                    ))}
                </select>
                {source.backup !== null && (
                  <label className="source-hot">
                    <input
                      type="checkbox"
                      className="market-check"
                      checked={source.hot}
                      onChange={(event) => set({ hot: event.target.checked })}
                    />
                    Hot
                  </label>
                )}
              </span>
              {eligible.length === 1 && source.backup === null && (
                <span className="source-note">Add a second account to have a backup.</span>
              )}
              {check?.backup && (
                <span className="source-note text-danger">
                  The backup has room for {formatCount(check.backup.spare)} but would need{" "}
                  {formatCount(check.backup.needed)} if a primary dropped.
                </span>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}

function trimmedOf(preview: StreamPreview | null) {
  const drafts = (preview?.selections ?? []).filter((selection) => selection.draft && (selection.trimmed ?? 0) > 0);
  const kept: Record<string, number> = {};
  for (const selection of drafts) Object.assign(kept, selection.kept ?? {});
  const names = Object.keys(kept);
  const shown = names.slice(0, 4).map((name) => `${name} keeps ATM ±${kept[name]}`);
  return {
    count: drafts.reduce((sum, selection) => sum + (selection.trimmed ?? 0), 0),
    windows: shown.join(", ") + (names.length > 4 ? ` and ${names.length - 4} more` : ""),
    crypto: drafts.some((selection) => selection.kind === "delta_crypto"),
    indian: drafts.some((selection) => selection.kind !== "delta_crypto"),
  };
}

function AddAccountButtons({
  brokers,
  crypto,
  indian,
  onAdd,
}: {
  brokers: Broker[];
  crypto: boolean;
  indian: boolean;
  onAdd: (broker: string) => void;
}) {
  const choices = brokers
    .filter(
      (broker) =>
        broker.stream?.recommended && ((broker.id === "delta" && crypto) || (broker.id !== "delta" && indian)),
    )
    .sort((a, b) => b.stream!.total - a.stream!.total);
  return (
    <span className="cap-adds">
      {choices.map((broker) => (
        <button key={broker.id} type="button" className="cap-add" onClick={() => onAdd(broker.id)}>
          <BrokerMark broker={broker.id} size="sm" />
          {broker.name}
          <span className="cap-add-total">+{formatCount(broker.stream!.total)}</span>
          {broker.stream!.oi === "no" && <span className="broker-chip-flag">No OI</span>}
        </button>
      ))}
    </span>
  );
}

function Capacity({
  preview,
  drafts,
  brokers,
  loading,
  error,
  onAddAccount,
}: {
  preview: StreamPreview | null;
  drafts: StreamSelectionInput[];
  brokers: Broker[];
  loading: boolean;
  error: string | null;
  onAddAccount: (broker: string) => void;
}) {
  const ids = new Set(
    drafts.flatMap((draft) => [...draft.accounts, ...(draft.backup_account_id ? [draft.backup_account_id] : [])]),
  );
  const carries = new Map<number, Set<string>>();
  for (const selection of preview?.selections ?? []) {
    if (!selection.draft) continue;
    const group = GROUPS.find((item) => item.group === KIND_GROUP[selection.kind])?.title;
    for (const share of selection.per_account) {
      if (share.count > 0 && group)
        carries.set(share.account_id, (carries.get(share.account_id) ?? new Set()).add(group));
    }
  }
  const backups = new Set(drafts.map((draft) => draft.backup_account_id).filter((id): id is number => id !== null));
  const accounts = (preview?.accounts ?? []).filter((account) => ids.has(account.id));
  const overflow = overflowOf(preview);
  const trimmed = trimmedOf(preview);
  const used = accounts.reduce((sum, account) => sum + account.used, 0);
  const limit = accounts.reduce((sum, account) => sum + account.capacity, 0);
  return (
    <section className="connect-section capacity" aria-labelledby="capacity-title" aria-busy={loading || undefined}>
      <div className="connect-head">
        <h2 id="capacity-title" className="connect-title">
          Streaming limits
        </h2>
        {preview && (
          <span className="cap-summary" aria-live="polite">
            Using <strong>≈ {formatCount(used)}</strong> of {formatCount(limit)}
            {overflow.unassigned > 0 && <> · ≈ {formatCount(overflow.unassigned)} don&apos;t fit</>}
            {loading && <span className="spinner spinner-inline" aria-hidden="true" />}
          </span>
        )}
      </div>
      {error && <p className="field-error">{error}</p>}
      {!preview && !error && <p className="connect-help">{loading ? "Counting…" : "Pick at least one market."}</p>}
      {preview && (
        <p className="connect-help">
          Counts are approximate: strikes are listed and expire every day. If a day&apos;s chain no longer fits, the
          farthest strikes are left out first.
        </p>
      )}
      {accounts.length > 0 && (
        <ul className="cap-list">
          {accounts.map((account) => {
            const share = account.capacity ? Math.min(1, account.used / account.capacity) : 0;
            const full = account.used >= account.capacity;
            return (
              <li key={account.id} className="cap-row">
                <BrokerMark broker={account.broker} size="sm" />
                <span className="cap-name">
                  {account.label}
                  <span className="market-meta">
                    {carries.has(account.id)
                      ? [...carries.get(account.id)!].join(", ")
                      : backups.has(account.id)
                        ? "Backup"
                        : account.broker_name}{" "}
                    · {account.connections} of {account.max_connections} connections
                    {account.no_oi.length > 0 && <span className="broker-chip-flag"> · No OI</span>}
                  </span>
                </span>
                <span className="cap-bar" aria-hidden="true">
                  <span
                    style={{ width: `${share * 100}%` }}
                    data-full={(full && overflow.unassigned > 0) || undefined}
                    data-trimmed={(full && trimmed.count > 0) || undefined}
                  />
                </span>
                <span className="cap-count">
                  {formatCount(account.used)} / {formatCount(account.capacity)}
                  <span className="market-meta">{account.unit}</span>
                </span>
                <button
                  type="button"
                  className="cap-more"
                  title={`Add another ${account.broker_name} account to stream ${formatCount(account.capacity)} more`}
                  onClick={() => onAddAccount(account.broker)}
                >
                  + Account
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {trimmed.count > 0 && overflow.unassigned === 0 && (
        <div className="cap-trimmed" aria-live="polite">
          <p>
            <strong>Over the limits by ≈ {formatCount(trimmed.count)}</strong>, so the farthest ITM and OTM strikes are
            left out: {trimmed.windows}. Add an account to keep every strike:
          </p>
          <AddAccountButtons brokers={brokers} crypto={trimmed.crypto} indian={trimmed.indian} onAdd={onAddAccount} />
        </div>
      )}
      {overflow.unassigned > 0 && (
        <div className="cap-overflow" role="alert">
          <p>
            <strong>≈ {formatCount(overflow.unassigned)} instruments don&apos;t fit</strong>, even with only ATM ±5
            strikes. Only what your accounts allow can stream. Pick fewer markets or expiries, or add an account:
          </p>
          <AddAccountButtons brokers={brokers} crypto={overflow.crypto} indian={overflow.indian} onAdd={onAddAccount} />
        </div>
      )}
    </section>
  );
}

export function MarketDataStep({
  instruments,
  active,
  onBack,
  onDone,
  onAddAccount,
  skip,
  embedded = false,
  onEdit,
}: {
  instruments: ReturnType<typeof useInstrumentDownload>;
  active: boolean;
  onBack: () => void;
  onDone: () => void;
  onAddAccount: (broker: string) => void;
  skip: React.ReactNode;
  embedded?: boolean;
  onEdit?: (id: number, add?: string[]) => void;
}) {
  const catalogDate = instruments.status?.current_date ?? null;
  const catalog = useApi<StreamCatalog>("/streams/catalog");
  const existing = useApi<StreamSelection[]>("/streams/selections");
  const brokers = useApi<Broker[]>("/brokers");
  const [picks, setPicks] = useState<Record<string, Pick> | null>(null);
  const [adding, setAdding] = useState(false);
  const [expanded, setExpanded] = useState<Record<Group, boolean>>({
    index: false,
    stock: false,
    commodity: false,
    crypto: false,
  });
  const [stocks, setStocks] = useState<Stocks>({ names: [], all: false });
  const [sources, setSources] = useState<Sources>({ indian: NO_SOURCE, crypto: NO_SOURCE });
  const [preview, setPreview] = useState<StreamPreview | null>(null);
  const [previewFor, setPreviewFor] = useState("");
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [counting, setCounting] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [conflict, setConflict] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const ticket = useRef(0);
  const reloadCatalog = catalog.reload;

  useEffect(() => {
    if (catalogDate && active) reloadCatalog();
  }, [catalogDate, active, reloadCatalog]);

  const hasDelta = (catalog.data?.accounts ?? []).some((account) => account.broker === "delta");
  const hasIndian = (catalog.data?.accounts ?? []).some((account) => account.broker !== "delta");
  const covering = useMemo(() => {
    const out: Record<string, Covered> = {};
    if (!onEdit || !existing.data) return out;
    for (const market of MARKETS) {
      const found = coveredBy(existing.data, market);
      if (found) out[market.name] = found;
    }
    return out;
  }, [onEdit, existing.data]);
  const current = useMemo(
    () =>
      Object.fromEntries(
        MARKETS.map((market) => {
          const pick = picks?.[market.name] ?? initialPick(market, hasDelta);
          return [market.name, covering[market.name] ? { ...pick, on: false } : pick];
        }),
      ),
    [picks, hasDelta, covering],
  );
  const stockOptions = useMemo(
    () => catalog.data?.kinds.find((kind) => kind.kind === "stock_fo")?.underlyings ?? [],
    [catalog.data],
  );
  const stockNames = useMemo(
    () => stockOptions.filter((underlying) => underlying.volrix !== false).map((underlying) => underlying.name),
    [stockOptions],
  );
  const unsupportedStocks = useMemo(
    () => stockOptions.filter((underlying) => underlying.volrix === false).map((underlying) => underlying.name),
    [stockOptions],
  );
  const drafts = useMemo(
    () => (catalog.data ? buildDrafts(current, stocks, stockNames, catalog.data, sources) : []),
    [current, stocks, stockNames, catalog.data, sources],
  );

  function pickSymbol(choice: SearchChoice) {
    if (onEdit && existing.data) {
      const stock = choice.stock ? stockCoveredBy(existing.data, choice.name) : null;
      if (stock) {
        onEdit(stock.id, stock.has ? undefined : [choice.name]);
        return;
      }
      const market = covering[choice.name];
      if (!choice.stock && market) {
        onEdit(market.id);
        return;
      }
    }
    if (choice.stock) {
      changeStocks({
        ...stocks,
        names: stocks.names.includes(choice.name) ? stocks.names : [...stocks.names, choice.name],
      });
      return;
    }
    change(choice.name, { ...current[choice.name], on: true });
  }
  const draftKey = JSON.stringify(drafts);
  const showPicker = embedded || adding || (existing.data !== undefined && existing.data.length === 0);

  useEffect(() => {
    if (!showPicker || !catalog.data?.date) return;
    const mine = ++ticket.current;
    const key = draftKey;
    if (drafts.length === 0) return;
    const timer = window.setTimeout(async () => {
      setCounting(true);
      try {
        const result = await api<StreamPreview>("/streams/preview", { body: { drafts, quotes: false } });
        if (mine !== ticket.current) return;
        setPreview(result);
        setPreviewFor(key);
        setPreviewError(null);
      } catch (reason) {
        if (mine !== ticket.current) return;
        setPreview(null);
        setPreviewError(reason instanceof ApiError ? reason.message : "Couldn't count the instruments.");
      } finally {
        if (mine === ticket.current) setCounting(false);
      }
    }, 450);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftKey, showPicker, catalog.data?.date]);

  const fits = overflowOf(preview).unassigned === 0;
  const counts = useMemo(() => {
    const byMarket: Record<string, number> = {};
    const byGroup: Partial<Record<Group, number>> = {};
    for (const selection of preview?.selections ?? []) {
      if (!selection.draft) continue;
      const group = KIND_GROUP[selection.kind];
      if (group) byGroup[group] = (byGroup[group] ?? 0) + selection.instruments - (selection.trimmed ?? 0);
      for (const underlying of selection.underlyings) {
        const name = selection.kind === "stock_fo" ? STOCKS : underlying.name;
        const left = underlying.instruments - (selection.trimmed_by?.[underlying.name] ?? 0);
        byMarket[name] = (byMarket[name] ?? 0) + left;
      }
    }
    return { byMarket, byGroup };
  }, [preview]);
  const blocked =
    drafts.length === 0
      ? null
      : !catalog.data?.date
        ? "Limits are checked once the instrument lists are ready."
        : counting || !preview || previewFor !== draftKey
          ? "Checking the streaming limits…"
          : previewError
            ? "Couldn't check the streaming limits."
            : fits
              ? null
              : "Even ATM ±5 doesn't fit. Pick fewer markets or expiries, or add an account.";

  const draftPreviews =
    preview && previewFor === draftKey ? preview.selections.filter((selection) => selection.draft) : [];
  const overlapping = onEdit
    ? drafts.flatMap((draft, index) => {
        const found = draftPreviews[index];
        const top = (found?.overlaps ?? []).find((overlap) => overlap.id !== null);
        const target = top ? existing.data?.find((selection) => selection.id === top.id) : undefined;
        return found && top && target ? [{ draft, found, top, target }] : [];
      })
    : [];

  function change(name: string, pick: Pick) {
    setPicks({ ...current, [name]: pick });
  }

  function changeStocks(next: Stocks) {
    setStocks(next);
    if (next.all || next.names.length > 0) change(STOCKS, { ...current[STOCKS], on: true });
  }

  async function save() {
    setFailure(null);
    setConflict(null);
    if (drafts.length === 0) {
      onDone();
      return;
    }
    setSaving(true);
    try {
      for (const draft of drafts) await api<StreamSelection>("/streams/selections", { body: draft });
      onDone();
    } catch (reason) {
      setFailure(reason instanceof ApiError ? reason.message : "Couldn't save what to stream. Try again.");
      const same = reason instanceof ApiError && reason.status === 409 ? reason.data : null;
      if (same && typeof same === "object" && "selection_id" in same && typeof same.selection_id === "number")
        setConflict(same.selection_id);
      existing.reload();
      setSaving(false);
    }
  }

  return (
    <section className={embedded ? "onboard cd-add" : "auth-card onboard"} aria-labelledby="auth-title">
      <div className="onboard-head">
        {embedded ? <h2 id="auth-title">Add markets</h2> : <h1 id="auth-title">Data streaming</h1>}
        {skip}
      </div>
      <p className="lede">
        {embedded
          ? "Pick markets to add to the stream. Their minute history downloads in the background."
          : "Pick what you trade to stream it live. Its minute history downloads in the background."}
      </p>
      <InstrumentLine status={instruments.status} error={instruments.error} />

      {catalog.error && <FormAlert>{catalog.error.message}</FormAlert>}
      {!catalog.data || !existing.data ? (
        <Skeleton lines={6} />
      ) : !showPicker ? (
        <>
          <ul className="ip-list stream-summary">
            {existing.data.map((selection) => (
              <li key={selection.id} className="ip-row">
                <span className="ip-name">
                  {selection.name}
                  <span className="ip-meta">
                    {selection.kind_name}
                    {selection.include_options && (
                      <>
                        {" "}
                        · {selection.option_expiry.label} ·{" "}
                        {selection.all_strikes ? "all strikes" : `ATM ±${selection.strikes}`}
                      </>
                    )}
                  </span>
                </span>
              </li>
            ))}
          </ul>
          <p className="connect-help">
            You already stream these. Change them any time on <Link href="/connections/streams">Data streaming</Link>.
          </p>
          <div className="onboard-actions">
            <Button variant="ghost" onClick={onBack}>
              Back
            </Button>
            <Button onClick={() => setAdding(true)}>+ Add markets</Button>
            <Button variant="primary" onClick={onDone}>
              Continue
            </Button>
          </div>
        </>
      ) : (
        <>
          <SymbolSearch
            stocks={stockNames}
            unsupported={unsupportedStocks}
            picked={(name, stock) => (stock ? stocks.all || stocks.names.includes(name) : current[name]?.on)}
            available={(market) => (market.group === "crypto" ? hasDelta : hasIndian)}
            onPick={pickSymbol}
            covered={
              onEdit && existing.data
                ? (name, stock) =>
                    stock ? Boolean(stockCoveredBy(existing.data!, name)?.has) : Boolean(covering[name])
                : undefined
            }
          />
          {!hasIndian && (
            <p className="connect-help">
              None of your brokers streams Indian markets yet. Add one to stream indices, stocks and commodities:
            </p>
          )}
          {!hasIndian && <AddAccountButtons brokers={brokers.data ?? []} crypto={false} indian onAdd={onAddAccount} />}
          {GROUPS.map((group) => {
            const disabled = group.group === "crypto" ? !hasDelta : !hasIndian;
            const markets = MARKETS.filter((market) => market.group === group.group);
            const open = expanded[group.group];
            const shown = open
              ? markets
              : markets.filter((market) => (current[market.name].on || covering[market.name]) && !disabled);
            const hidden = markets.length - shown.length;
            return (
              <section key={group.group} className="connect-section market-group" aria-label={group.title}>
                <div className="connect-head">
                  <h2 className="connect-title">
                    {group.title}
                    {counts.byGroup[group.group] !== undefined && shown.some((market) => current[market.name].on) && (
                      <span className="group-count"> · ≈ {formatCount(counts.byGroup[group.group])} symbols</span>
                    )}
                  </h2>
                  {disabled && group.group === "crypto" ? (
                    <Button size="sm" variant="ghost" onClick={() => onAddAccount("delta")}>
                      + Connect Delta Exchange
                    </Button>
                  ) : (
                    (hidden > 0 || open) && (
                      <Button
                        size="sm"
                        variant="ghost"
                        aria-expanded={open}
                        onClick={() => setExpanded({ ...expanded, [group.group]: !open })}
                      >
                        {open
                          ? "Show picked only"
                          : shown.length > 0
                            ? `+ ${hidden} more`
                            : group.group === "stock"
                              ? "+ Add stocks"
                              : `Show ${hidden} markets`}
                      </Button>
                    )
                  )}
                </div>
                {shown.length > 0 && (
                  <div className="market-list">
                    {shown.map((market) => (
                      <MarketRow
                        key={market.name}
                        market={market}
                        pick={{ ...current[market.name], on: current[market.name].on && !disabled }}
                        disabled={disabled}
                        futureLabel={group.future}
                        futureTitle={group.futureTitle}
                        count={current[market.name].on && !disabled ? counts.byMarket[market.name] : undefined}
                        meta={
                          market.name === STOCKS
                            ? stocks.all
                              ? `All ${formatCount(stockNames.length)}`
                              : `${stocks.names.length} picked`
                            : undefined
                        }
                        onChange={(pick) => change(market.name, pick)}
                        covered={
                          covering[market.name] && onEdit
                            ? { ...covering[market.name], onEdit: () => onEdit(covering[market.name].id) }
                            : undefined
                        }
                      />
                    ))}
                  </div>
                )}
                {group.group === "stock" && shown.length > 0 && !covering[STOCKS] && (
                  <StockPicker value={stocks} available={stockNames} disabled={disabled} onChange={changeStocks} />
                )}
              </section>
            );
          })}
          <p className="connect-help market-legend">
            W = weekly, M = monthly, D = daily expiries, nearest first.{" "}
            {embedded ? null : (
              <>
                Cash stocks and stock lists are on <Link href="/connections/streams">Data streaming</Link> after setup.
              </>
            )}
          </p>
          {failure && (
            <FormAlert>
              {failure}
              {conflict !== null && onEdit && (
                <>
                  {" "}
                  <Button size="sm" variant="ghost" onClick={() => onEdit(conflict)}>
                    Edit it
                  </Button>
                </>
              )}
            </FormAlert>
          )}
          {overlapping.map(({ draft, found, top, target }) => (
            <div key={`${draft.kind}-${top.id}`} className="cap-trimmed market-overlap" role="status">
              <p>
                <strong>
                  {formatCount(top.count)} of these {formatCount(found.instruments)}
                </strong>{" "}
                ({draftTitle(draft)}) are already streamed by “{target.name}”. An instrument in two selections
                streams once per account, so keep one selection per market where you can.
              </p>
              {target.kind === draft.kind && onEdit && (
                <span className="cap-adds">
                  <Button size="sm" onClick={() => onEdit(target.id, draft.underlyings)}>
                    Add {draftTitle(draft)} to “{target.name}” instead
                  </Button>
                </span>
              )}
            </div>
          ))}
          {catalog.data.date && drafts.length > 0 && (
            <SourcesPanel
              catalog={catalog.data}
              drafts={drafts}
              sources={sources}
              preview={preview}
              onChange={setSources}
            />
          )}
          {catalog.data.date && drafts.length > 0 && (
            <Capacity
              preview={preview}
              drafts={drafts}
              brokers={brokers.data ?? []}
              loading={counting}
              error={previewError}
              onAddAccount={onAddAccount}
            />
          )}
          <div className="connect-actions">
            <p className="connect-footnote market-estimate">{blocked}</p>
            <Button
              variant="ghost"
              onClick={() => (embedded ? onBack() : existing.data?.length ? setAdding(false) : onBack())}
              disabled={saving}
            >
              {embedded || existing.data?.length ? "Cancel" : "Back"}
            </Button>
            <Button
              variant="primary"
              onClick={save}
              busy={saving}
              busyLabel="Saving…"
              disabled={blocked !== null || (embedded && drafts.length === 0)}
            >
              {embedded ? "Add to stream" : drafts.length > 0 ? "Save and continue" : "Continue"}
            </Button>
          </div>
        </>
      )}
    </section>
  );
}
