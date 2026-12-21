"use client";

import { Fragment, useEffect, useState } from "react";

import type { BrokerSymbol, Instrument, InstrumentSearch, InstrumentStatus } from "@/lib/api";
import { formatCount, formatDate } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { BROKER_NAMES, InstrumentBrowse } from "./instrument-browse";
import { sourceTone, useInstrumentStatus } from "./instrument-status";
import { SortHeader } from "./sortable";
import { Button, EmptyState, Notice, Skeleton, StatusPill } from "./ui";

const SEGMENTS = [
  { value: "", label: "All segments" },
  { value: "NSE_EQ", label: "NSE cash" },
  { value: "NSE_FO", label: "NSE F&O" },
  { value: "BSE_EQ", label: "BSE cash" },
  { value: "BSE_FO", label: "BSE F&O" },
  { value: "MCX_FO", label: "MCX" },
  { value: "DELTA_FO", label: "Delta (crypto)" },
  { value: "NSE_INDEX", label: "NSE indices" },
  { value: "BSE_INDEX", label: "BSE indices" },
];

const TYPE_LABEL: Record<Instrument["instrument_type"], string> = {
  EQ: "Equity",
  FUT: "Future",
  CE: "Call",
  PE: "Put",
  INDEX: "Index",
};

function quantityUnit(instrument: Instrument, mapped: BrokerSymbol): string {
  if (!instrument.tradable) return "Not tradable";
  if (mapped.qty_multiplier === null) return "Quantity unit not verified; orders blocked";
  if (instrument.segment.endsWith("_EQ")) return "Quantity in shares";
  if (instrument.segment === "DELTA_FO") {
    const contract = instrument.contract;
    return contract?.contract_value
      ? `Quantity in contracts (1 = ${contract.contract_value} ${contract.contract_unit ?? ""})`.replace(" )", ")")
      : "Quantity in contracts";
  }
  return mapped.qty_multiplier === 1 ? "Quantity in lots" : `1 lot = ${formatCount(mapped.qty_multiplier)} units`;
}

function listsText(status: InstrumentStatus | undefined): string {
  if (!status?.current_date) return "Look up any NSE, BSE or MCX instrument and its symbol at each of your brokers.";
  const age = status.current_date === status.today ? "today's" : "not updated today";
  return `${formatCount(status.instrument_count)} instruments from the ${formatDate(status.current_date)} lists (${age}). They download every morning at the time under Schedules.`;
}

export function InstrumentsPanel() {
  const { status, running, finished, failure, start } = useInstrumentStatus();
  const [query, setQuery] = useState("");
  const [segment, setSegment] = useState("");
  const [debounced, setDebounced] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const [mode, setMode] = useState<"search" | "browse">("search");

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(query.trim()), 250);
    return () => clearTimeout(timer);
  }, [query]);

  const path = debounced
    ? `/instruments/search?q=${encodeURIComponent(debounced)}${segment ? `&segment=${segment}` : ""}&limit=60`
    : null;
  const search = useApi<InstrumentSearch>(path);

  const accountBrokers = status.data?.sources.filter((source) => source.has_account) ?? [];
  const columns = accountBrokers.length
    ? accountBrokers
    : (status.data?.sources.filter((source) => source.role === "primary") ?? []);
  const sortColumns: SortColumns<Instrument> = {
    instrument: (instrument) => instrument.display_name,
    type: (instrument) => `${TYPE_LABEL[instrument.instrument_type]} ${instrument.expiry ?? ""}`,
    lot: (instrument) => (instrument.tradable ? instrument.lot_size : null),
    ...Object.fromEntries(
      columns.map((source) => [`broker:${source.source}`, (instrument: Instrument) => instrument.brokers[source.source]?.symbol]),
    ),
  };
  const table = useSort("instrument-search", sortColumns);
  const noData = status.data && status.data.current_date === null;
  const failed = status.data?.sources.filter((source) => source.last_error) ?? [];

  return (
    <>
      <div className="settings-row instruments-row">
        <div className="settings-row-text">
          <span className="settings-row-label">Instrument lists</span>
          <span className="field-hint">
            {running ? "Downloading today's lists…" : listsText(status.data)}
          </span>
        </div>
        <Button id="instruments-update" size="sm" onClick={() => void start()} busy={running} busyLabel="Updating…">
          Update now
        </Button>
      </div>

      {status.error && <Notice tone="danger">{status.error.message}</Notice>}
      {failure && <Notice tone="danger">{failure}</Notice>}
      {finished && failed.length === 0 && <Notice tone="success">Instrument lists updated.</Notice>}
      {status.data && status.data.sources.length > 0 && (
        <ul className="instrument-sources" aria-label="Lists by source">
          {status.data.sources.map((source) => {
            const state = sourceTone(source);
            const updating = status.data?.running_sources.includes(source.source);
            return (
              <li key={source.source} title={source.last_error ?? undefined}>
                <span>{source.name}</span>
                <StatusPill tone={updating ? "info" : state.tone}>{updating ? "Updating" : state.label}</StatusPill>
              </li>
            );
          })}
        </ul>
      )}
      {!noData && (
        <div className="conn-view-switch" role="group" aria-label="View">
          {(["search", "browse"] as const).map((value) => (
            <Button
              key={value}
              size="sm"
              variant={mode === value ? "primary" : "secondary"}
              aria-pressed={mode === value}
              onClick={() => setMode(value)}
            >
              {value === "search" ? "Search" : "Browse chains"}
            </Button>
          ))}
        </div>
      )}
      {noData ? (
        <EmptyState title="No instrument lists yet">
          They download every morning at the time under Schedules. Use Update now to get them now.
        </EmptyState>
      ) : mode === "browse" ? (
        <InstrumentBrowse />
      ) : (
        <>
          <div className="search-bar conn-instrument-filters" role="search">
            <div className="field search-field">
              <label htmlFor="instrument-query">Search</label>
              <input
                id="instrument-query"
                type="search"
                placeholder="NIFTY 23 NOV 20050 CE, SBIN, CRUDEOIL FUT…"
                autoComplete="off"
                spellCheck={false}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="instrument-segment">Segment</label>
              <select id="instrument-segment" value={segment} onChange={(event) => setSegment(event.target.value)}>
                {SEGMENTS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {search.error && path && <Notice tone="danger">{search.error.message}</Notice>}
          {path && search.loading && !search.data && <Skeleton lines={5} />}
          {!path && <p className="muted">Type a name, a symbol from any broker, or a key like NSE_FO:64116.</p>}

          {path && search.data && search.data.results.length === 0 && (
            <p className="muted">Nothing matches “{debounced}”.</p>
          )}

          {path && search.data && search.data.results.length > 0 && (
            <div className="table-surface">
              <div className="table-scroll conn-responsive-table conn-search-table">
                <table className="data-table data-table-hover" aria-label="Instrument search results" role="table">
                  <thead role="rowgroup">
                    <tr>
                      <SortHeader table={table} column="instrument">Instrument</SortHeader>
                      <SortHeader table={table} column="type">Type</SortHeader>
                      <SortHeader table={table} column="lot" className="num" end>
                        Lot
                      </SortHeader>
                      {columns.map((source) => (
                        <SortHeader key={source.source} table={table} column={`broker:${source.source}`}>
                          {source.name}
                        </SortHeader>
                      ))}
                    </tr>
                  </thead>
                  <tbody role="rowgroup">
                    {table.apply(search.data.results).map((instrument) => {
                      const expanded = open === instrument.key;
                      return (
                        <Fragment key={instrument.key}>
                          <tr role="row">
                            <td className="conn-search-heading" role="cell">
                              <button
                                type="button"
                                className="row-toggle"
                                aria-expanded={expanded}
                                onClick={() => setOpen(expanded ? null : instrument.key)}
                              >
                                <span className="cell-title">{instrument.display_name}</span>
                                <span className="cell-meta mono">{instrument.key}</span>
                              </button>
                            </td>
                            <td role="cell">
                              <span className="conn-mobile-label" aria-hidden="true">
                                Type
                              </span>
                              {TYPE_LABEL[instrument.instrument_type]}
                              {instrument.expiry && <span className="cell-meta">{formatDate(instrument.expiry)}</span>}
                            </td>
                            <td className="num" role="cell">
                              <span className="conn-mobile-label" aria-hidden="true">
                                Lot
                              </span>
                              {instrument.tradable ? formatCount(instrument.lot_size) : "—"}
                            </td>
                            {columns.map((source) => {
                              const mapped = instrument.brokers[source.source];
                              return (
                                <td key={source.source} className="mono" role="cell">
                                  <span className="conn-mobile-label" aria-hidden="true">
                                    {source.name}
                                  </span>
                                  {mapped ? mapped.symbol : <span className="muted">Not listed</span>}
                                </td>
                              );
                            })}
                          </tr>
                          {expanded && (
                            <tr className="detail-row" role="row">
                              <td colSpan={3 + columns.length} role="cell">
                                <InstrumentDetail instrument={instrument} />
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              {search.data.truncated && (
                <p className="table-footnote">
                  Showing the first {search.data.results.length}. Add words to narrow it down.
                </p>
              )}
            </div>
          )}
        </>
      )}
    </>
  );
}

function InstrumentDetail({ instrument }: { instrument: Instrument }) {
  const facts = [
    { term: "Exchange token", value: String(instrument.token) },
    { term: "Tick size", value: instrument.tick_size ? `₹${instrument.tick_size}` : "—" },
    { term: "Strike", value: instrument.strike ? `₹${Number(instrument.strike).toLocaleString("en-IN")}` : "—" },
    {
      term: "Largest single order",
      value: instrument.max_order_qty ? `${formatCount(instrument.max_order_qty)} units` : "No limit known",
    },
  ];
  const mapped = Object.entries(instrument.brokers).filter(
    (entry): entry is [string, BrokerSymbol] => entry[1] !== null,
  );
  return (
    <div className="instrument-detail">
      <dl className="fact-grid">
        {facts.map((fact) => (
          <div key={fact.term}>
            <dt>{fact.term}</dt>
            <dd>{fact.value}</dd>
          </div>
        ))}
      </dl>
      <ul className="plain-list broker-symbols">
        {mapped.map(([broker, symbol]) => (
          <li key={broker}>
            <span className="cell-title">{BROKER_NAMES[broker] ?? broker}</span>{" "}
            <span className="mono">{symbol.symbol}</span>
            <span className="cell-meta">
              Token {symbol.token} · {symbol.exchange} · {quantityUnit(instrument, symbol)}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
