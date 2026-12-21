"use client";

import { useMemo, useState } from "react";

import { formatCount, formatDate, formatRupees } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { SortHeader } from "./sortable";
import { DefinitionList, Notice, Skeleton } from "./ui";

type Underlying = {
  name: string;
  segment: string;
  types: string[];
  lot_size: number | null;
  nearest_expiry: string | null;
  expiry_count: number;
};
type Expiry = {
  expiry: string;
  days_to_expiry: number;
  monthly: boolean;
  strike_count: number;
};
type LegBroker = { symbol: string; token: string; exchange: string };
type Leg = {
  key: string;
  token: number;
  symbol: string;
  lot_size: number;
  tick_size: string | null;
  max_order_qty: number | null;
  brokers: Record<string, LegBroker>;
};
type Chain = {
  brokers: string[];
  lot_size: number | null;
  tick_size: string | null;
  strike_step: number | null;
  strikes: number[];
  future: Leg | null;
  rows: { strike: number; ce: Leg | null; pe: Leg | null }[];
};
type Future = Leg & { expiry: string; days_to_expiry: number; brokers: Record<string, LegBroker> };

const SEGMENTS = [
  { value: "NSE_FO", label: "NSE F&O" },
  { value: "BSE_FO", label: "BSE F&O" },
  { value: "MCX_FO", label: "MCX" },
];
export const BROKER_NAMES: Record<string, string> = {
  angelone: "Angel One",
  kite: "Kite",
  fyers: "FYERS",
  fivepaisa: "5paisa",
  pocketful: "Pocketful",
  upstox: "Upstox",
  arrow: "Arrow",
  nubra: "Nubra",
  kotak: "Kotak Neo",
  delta: "Delta",
};

function expiryLabel(expiry: Expiry): string {
  const days = expiry.days_to_expiry === 0 ? "today" : `${expiry.days_to_expiry} days`;
  return `${formatDate(expiry.expiry)} · ${expiry.monthly ? "monthly" : "weekly"} · ${days} · ${expiry.strike_count} strikes`;
}

export function InstrumentBrowse() {
  const [segment, setSegment] = useState("NSE_FO");
  const [picked, setPicked] = useState<string | null>(null);
  const [pickedExpiry, setPickedExpiry] = useState<string | null>(null);
  const [pickedBroker, setPickedBroker] = useState<string | null>(null);

  const underlyings = useApi<{ results: Underlying[] }>(`/instruments/underlyings?segment=${segment}&limit=2000`);
  const list = underlyings.data?.results.filter((u) => u.segment === segment) ?? [];
  const current =
    list.find((u) => u.name === picked) ?? list.find((u) => u.name === "NIFTY" || u.name === "SENSEX") ?? list[0];
  const hasOptions = Boolean(current?.types.includes("CE") || current?.types.includes("PE"));
  const base = current ? `underlying=${encodeURIComponent(current.name)}&segment=${segment}` : null;

  const expiries = useApi<{ underlying: string; expiries: Expiry[] }>(
    base && hasOptions ? `/instruments/expiries?${base}&type=OPT` : null,
  );
  const options = expiries.data && expiries.data.underlying === current?.name ? expiries.data.expiries : [];
  const expiry = options.find((e) => e.expiry === pickedExpiry) ?? options[0];
  const chain = useApi<Chain>(base && expiry ? `/instruments/chain?${base}&expiry=${expiry.expiry}&brokers=all` : null);
  const futures = useApi<{ underlying: string; futures: Future[] }>(
    base && !hasOptions ? `/instruments/futures?${base}` : null,
  );

  const brokers = chain.data?.brokers ?? [];
  const broker =
    pickedBroker && brokers.includes(pickedBroker) ? pickedBroker : (brokers.find((b) => b === "kite") ?? brokers[0]);

  return (
    <>
      <div className="search-bar conn-instrument-filters">
        <div className="field">
          <label htmlFor="browse-segment">Segment</label>
          <select
            id="browse-segment"
            value={segment}
            onChange={(event) => {
              setSegment(event.target.value);
              setPicked(null);
              setPickedExpiry(null);
            }}
          >
            {SEGMENTS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="browse-underlying">Underlying</label>
          <select
            id="browse-underlying"
            value={current?.name ?? ""}
            disabled={!list.length}
            onChange={(event) => {
              setPicked(event.target.value);
              setPickedExpiry(null);
            }}
          >
            {list.map((u) => (
              <option key={u.name} value={u.name}>
                {u.name}
              </option>
            ))}
          </select>
        </div>
        {hasOptions && (
          <div className="field">
            <label htmlFor="browse-expiry">Expiry</label>
            <select
              id="browse-expiry"
              value={expiry?.expiry ?? ""}
              disabled={!options.length}
              onChange={(event) => setPickedExpiry(event.target.value)}
            >
              {options.map((e) => (
                <option key={e.expiry} value={e.expiry}>
                  {expiryLabel(e)}
                </option>
              ))}
            </select>
          </div>
        )}
        {hasOptions && brokers.length > 0 && (
          <div className="field">
            <label htmlFor="browse-broker">Symbols at</label>
            <select id="browse-broker" value={broker} onChange={(event) => setPickedBroker(event.target.value)}>
              {brokers.map((b) => (
                <option key={b} value={b}>
                  {BROKER_NAMES[b] ?? b}
                </option>
              ))}
            </select>
          </div>
        )}
      </div>

      {[underlyings, expiries, chain, futures].map(
        (state, n) =>
          state.error && (
            <Notice key={n} tone="danger">
              {state.error.message}
            </Notice>
          ),
      )}
      {(underlyings.loading || (hasOptions ? chain.loading : futures.loading)) && !chain.data && !futures.data && (
        <Skeleton lines={6} />
      )}

      {hasOptions && chain.data && expiry && <ChainTable chain={chain.data} broker={broker} />}
      {!hasOptions && futures.data && futures.data.underlying === current?.name && (
        <FuturesTable futures={futures.data.futures} />
      )}
    </>
  );
}

type ChainRow = Chain["rows"][number];

function ChainTable({ chain, broker }: { chain: Chain; broker: string | undefined }) {
  const symbol = (leg: Leg | null) => (leg && broker ? leg.brokers[broker]?.symbol : undefined);
  const columns = useMemo<SortColumns<ChainRow>>(
    () => ({
      call: (row) => (row.ce && broker ? row.ce.brokers[broker]?.symbol : null),
      callKey: (row) => row.ce?.key,
      strike: (row) => row.strike,
      putKey: (row) => row.pe?.key,
      put: (row) => (row.pe && broker ? row.pe.brokers[broker]?.symbol : null),
    }),
    [broker],
  );
  const table = useSort("instrument-browse.chain", columns);
  const first = chain.rows.find((row) => row.ce ?? row.pe);
  const sample = first?.ce ?? first?.pe;
  return (
    <>
      <DefinitionList
        items={[
          { term: "Strikes", value: `${formatCount(chain.strikes.length)} · step ${chain.strike_step ?? "—"}` },
          { term: "Lot size", value: formatCount(chain.lot_size) },
          { term: "Tick size", value: formatRupees(chain.tick_size) },
          {
            term: "Largest single order",
            value: sample?.max_order_qty ? `${formatCount(sample.max_order_qty)} units` : "—",
          },
          {
            term: "Future",
            value: chain.future ? <span className="mono">{chain.future.key}</span> : "None this expiry",
          },
        ]}
      />
      <div className="table-surface">
        <div className="table-scroll" role="region" aria-label="Option chain" tabIndex={0}>
          <table className="data-table data-table-hover">
            <thead>
              <tr>
                <SortHeader table={table} column="call">
                  Call{broker ? ` · ${BROKER_NAMES[broker] ?? broker}` : ""}
                </SortHeader>
                <SortHeader table={table} column="callKey">Call key</SortHeader>
                <SortHeader table={table} column="strike" className="num" end>
                  Strike
                </SortHeader>
                <SortHeader table={table} column="putKey">Put key</SortHeader>
                <SortHeader table={table} column="put">
                  Put{broker ? ` · ${BROKER_NAMES[broker] ?? broker}` : ""}
                </SortHeader>
              </tr>
            </thead>
            <tbody>
              {table.apply(chain.rows).map((row) => (
                <tr key={row.strike}>
                  <td className="mono">
                    {symbol(row.ce) ?? <span className="muted">{row.ce ? "Not listed" : "—"}</span>}
                  </td>
                  <td className="mono">{row.ce?.key ?? "—"}</td>
                  <td className="num cell-title">{row.strike.toLocaleString("en-IN")}</td>
                  <td className="mono">{row.pe?.key ?? "—"}</td>
                  <td className="mono">
                    {symbol(row.pe) ?? <span className="muted">{row.pe ? "Not listed" : "—"}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}

function FuturesTable({ futures }: { futures: Future[] }) {
  const brokers = Array.from(new Set(futures.flatMap((f) => Object.keys(f.brokers))));
  const brokerKey = brokers.join(",");
  const columns = useMemo<SortColumns<Future>>(
    () => ({
      expiry: (future) => Date.parse(future.expiry),
      key: (future) => future.key,
      lot: (future) => future.lot_size,
      ...Object.fromEntries(
        brokerKey
          .split(",")
          .filter(Boolean)
          .map((b) => [`broker:${b}`, (future: Future) => future.brokers[b]?.symbol]),
      ),
    }),
    [brokerKey],
  );
  const table = useSort("instrument-browse.futures", columns);
  return (
    <div className="table-surface">
      <div className="table-scroll" role="region" aria-label="Futures contracts" tabIndex={0}>
        <table className="data-table data-table-hover">
          <thead>
            <tr>
              <SortHeader table={table} column="expiry">Expiry</SortHeader>
              <SortHeader table={table} column="key">Key</SortHeader>
              <SortHeader table={table} column="lot" className="num" end>
                Lot
              </SortHeader>
              {brokers.map((b) => (
                <SortHeader key={b} table={table} column={`broker:${b}`}>
                  {BROKER_NAMES[b] ?? b}
                </SortHeader>
              ))}
            </tr>
          </thead>
          <tbody>
            {table.apply(futures).map((future) => (
              <tr key={future.key}>
                <td>
                  {formatDate(future.expiry)}
                  <span className="cell-meta">
                    {future.days_to_expiry === 0 ? "Today" : `${future.days_to_expiry} days`}
                  </span>
                </td>
                <td className="mono">{future.key}</td>
                <td className="num">{formatCount(future.lot_size)}</td>
                {brokers.map((b) => (
                  <td key={b} className="mono">
                    {future.brokers[b]?.symbol ?? <span className="muted">Not listed</span>}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
