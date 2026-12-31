"use client";

import { useState } from "react";

import type { OutlineAmount, OutlineInput, OutlineLeg, StrategyCodeCheck } from "@/lib/api";
import { formatCount } from "@/lib/format";
import { useApi } from "@/lib/use-api";

import { InfoTip } from "./compact-ui";
import { Button, Switch } from "./ui";

type Underlying = { name: string; segment: string; lot_value: number | null };

const SEGMENT_ORDER = ["NSE_FO", "BSE_FO", "MCX_FO", "NSE_EQ"];
const DELTA_UNITS: Record<string, { size: number; unit: string }> = {
  BTC: { size: 0.001, unit: "BTC" },
  ETH: { size: 0.01, unit: "ETH" },
};

export type SizeRow = { key: string; label: string; multiplier: number };

function plural(count: number, one: string, many = `${one}s`): string {
  return `${formatCount(count)} ${count === 1 ? one : many}`;
}

type Amount = { given: boolean; value: number | null; perLot: boolean; expression: string | null; from: string | null };

const NOT_GIVEN: Amount = { given: false, value: null, perLot: false, expression: null, from: null };

function amountOf(amount: OutlineAmount, extra: Record<string, unknown>, inputs: OutlineInput[]): Amount {
  if (!amount) return NOT_GIVEN;
  const perLot = amount.lot_sizes !== undefined;
  const count = amount.value ?? amount.lot_sizes ?? amount.times ?? 1;
  const unknown = { given: true, value: null, perLot, expression: amount.expression ?? "…", from: null };
  if (!amount.input) {
    return amount.value !== undefined || perLot ? { ...unknown, value: count, expression: null } : unknown;
  }
  const input = inputs.find((item) => item.name === amount.input);
  const set = extra[amount.input] !== undefined;
  if (!set && (!input || input.required || input.expression)) return unknown;
  const value = set ? extra[amount.input] : input?.default;
  if (value === null && amount.times === undefined && !perLot) return NOT_GIVEN;
  if (typeof value !== "number" || !Number.isFinite(value)) return unknown;
  return { given: true, value: value * count, perLot, expression: null, from: amount.input };
}

type LegSize = {
  lots: number | null;
  units: number | null;
  from: string | null;
  unknown: string | null;
  refused: string | null;
};

const NO_SIZE: LegSize = { lots: null, units: null, from: null, unknown: null, refused: null };

function wholeOf(value: number): number | null {
  const rounded = Math.round(value);
  return Math.abs(value - rounded) < 1e-9 ? rounded : null;
}

function refused(from: string | null, reason: string): LegSize {
  return { ...NO_SIZE, from, refused: reason };
}

/** The size a leg sends, read the way the strategy reads it: addLeg uses lots before qty, placeOrder qty before lots. */
export function legSize(
  leg: OutlineLeg,
  lotSize: number | null,
  extra: Record<string, unknown>,
  inputs: OutlineInput[],
  delta = false,
): LegSize {
  const lots = amountOf(leg.lots, extra, inputs);
  const qty = amountOf(leg.qty, extra, inputs);
  const qtyFirst = leg.kind === "order" && !delta;
  if (qtyFirst && !qty.given && !lots.given) return refused(null, "It has no qty or lots");
  const lotsUsed = lots.given && !(qtyFirst ? qty.given : lots.value === 0);
  const unit = delta ? "contracts" : "lots";
  if (delta && lotsUsed && qty.given) {
    if (lots.value === null || qty.value === null) return { ...NO_SIZE, unknown: lots.expression ?? qty.expression };
    if (qty.perLot ? qty.value !== lots.value : lotSize && Math.abs(qty.value / lotSize - lots.value) > 1e-9) {
      return refused(null, "Its qty and lots don't match");
    }
  }
  if (lotsUsed) {
    if (lots.value === null) return { ...NO_SIZE, unknown: lots.expression };
    if (lots.perLot && lotSize === null) return { ...NO_SIZE, unknown: "the lot size" };
    const count = wholeOf(lots.perLot ? lots.value * (lotSize ?? 1) : lots.value);
    if (count === null || count <= 0) {
      return refused(lots.from, `${formatCount(lots.value)} isn't a whole number of ${unit} above 0`);
    }
    return { ...NO_SIZE, lots: count, from: lots.from };
  }
  if (!qty.given) {
    return lots.given ? refused(lots.from, "lots=0 needs a qty") : { ...NO_SIZE, lots: 1 };
  }
  if (qty.value === null) return { ...NO_SIZE, unknown: qty.expression };
  if (qty.value === 0 && !qtyFirst && !delta && !lots.given) return { ...NO_SIZE, lots: 1, from: qty.from };
  if (qty.value <= 0) return refused(qty.from, "Its qty isn't above 0");
  const count = wholeOf(qty.perLot ? qty.value : lotSize ? qty.value / lotSize : NaN);
  if (count !== null && count > 0) return { ...NO_SIZE, lots: count, from: qty.from };
  if (qty.perLot) return refused(qty.from, `${formatCount(qty.value)} × the lot size isn't a whole number of ${unit}`);
  if (delta && lotSize) return refused(qty.from, `qty ${qty.value} isn't a whole number of contracts`);
  return { ...NO_SIZE, units: qty.value, from: qty.from };
}

function legTitle(leg: OutlineLeg, index: number): string {
  return leg.name ?? leg.remark ?? (leg.kind === "order" ? `Order ${index + 1}` : `Leg ${index + 1}`);
}

function instrumentOf(leg: OutlineLeg, symbol: string): string {
  if (leg.kind === "order") return leg.symbol ?? "Instrument set in code";
  const types = leg.option_type?.filter((item) => item !== "FUT" && item !== "EQ") ?? [];
  if (leg.segment === "FUT" || leg.option_type?.includes("FUT")) return `${symbol} FUT`;
  if (leg.option_type?.includes("EQ")) return symbol;
  return types.length > 0 ? `${symbol} ${types.join("/")}` : `${symbol} option`;
}

function useLotSize(symbol: string, segment: string, skip: boolean): { lotSize: number | null; found: string | null } {
  const name = symbol.trim().toUpperCase();
  const path =
    skip || !name
      ? null
      : `/instruments/underlyings?q=${encodeURIComponent(name)}&limit=50${segment ? `&segment=${segment}` : ""}`;
  const result = useApi<{ results: Underlying[] }>(path);
  const matches = (result.data?.results ?? []).filter((item) => item.name.toUpperCase() === name);
  matches.sort((a, b) => SEGMENT_ORDER.indexOf(a.segment) - SEGMENT_ORDER.indexOf(b.segment));
  const match = matches.find((item) => item.lot_value) ?? null;
  if (segment === "NSE_EQ") return { lotSize: 1, found: "NSE cash" };
  return { lotSize: match?.lot_value ?? null, found: match ? match.segment.replace("_", " ") : null };
}

export function LegSizes({
  check,
  checking,
  stale,
  onCheck,
  symbol,
  segment,
  delta,
  extra,
  rows,
  hasCode,
}: {
  hasCode: boolean;
  check: StrategyCodeCheck | null;
  checking: boolean;
  stale: boolean;
  onCheck: () => void;
  symbol: string;
  segment: string;
  delta: boolean;
  extra: Record<string, unknown>;
  rows: SizeRow[];
}) {
  const outline = check?.outline;
  const { lotSize, found } = useLotSize(symbol, segment, delta || !outline || outline.legs.length === 0);
  const coin = DELTA_UNITS[symbol.trim().toUpperCase().replace(/USD$/, "")];
  const unit = delta ? "contract" : "lot";

  let body: React.ReactNode;
  if (!hasCode) {
    body = <p className="leg-sizes-empty">Add code to see each leg.</p>;
  } else if (!check || stale) {
    body = (
      <div className="leg-sizes-empty">
        <span>{stale ? "Code changed since the check." : "Check the code to see each leg."}</span>
        <Button size="sm" onClick={onCheck} busy={checking} busyLabel="Checking…">
          Check code
        </Button>
      </div>
    );
  } else if (!check.ok) {
    body = <p className="leg-sizes-empty">Fix the code to see its legs.</p>;
  } else if (!outline) {
    body = <p className="leg-sizes-empty">This backend doesn&apos;t list legs yet.</p>;
  } else if (outline.legs.length === 0) {
    body = (
      <p className="leg-sizes-empty">
        No addLeg, add_managed_leg or placeOrder call found in <span className="mono">{outline.class_name}</span>.
      </p>
    );
  } else {
    body = (
      <ul className="leg-sizes">
        {outline.legs.map((leg, index) => {
          const size = legSize(leg, delta ? (coin?.size ?? null) : lotSize, extra, outline.inputs, delta);
          const side = leg.side?.join("/") ?? "BUY/SELL";
          return (
            <li key={`${leg.line}-${index}`} className="leg-size">
              <div className="leg-size-head">
                <span className="leg-size-name">{legTitle(leg, index)}</span>
                <span className="leg-size-meta">
                  <span className={`leg-side leg-side-${side.toLowerCase().replace("/", "-")}`}>{side}</span>
                  {instrumentOf(leg, symbol || "Underlying")}
                  {leg.repeated && <span className="leg-size-tag">in a loop, per pass</span>}
                  <span className="leg-size-line">line {leg.line}</span>
                </span>
              </div>
              <ul className="leg-size-rows">
                {rows.map((row) => {
                  let text: string;
                  if (size.lots !== null) {
                    const total = size.lots * row.multiplier;
                    const units = delta
                      ? coin
                        ? ` · ${Number((total * coin.size).toFixed(6))} ${coin.unit}`
                        : ""
                      : lotSize
                        ? ` · ${formatCount(total * lotSize)} qty`
                        : "";
                    text = `${plural(size.lots, unit)} × ${row.multiplier} = ${plural(total, unit)}${units}`;
                  } else if (size.units !== null) {
                    text = `${formatCount(size.units)} qty × ${row.multiplier} = ${formatCount(size.units * row.multiplier)} qty`;
                  } else if (size.refused) {
                    text = "refused at entry";
                  } else {
                    text = `size worked out at entry × ${row.multiplier}`;
                  }
                  return (
                    <li key={row.key}>
                      <span className="leg-size-account">{row.label}</span>
                      <span className="leg-size-value">{text}</span>
                    </li>
                  );
                })}
              </ul>
              {size.refused && <p className="leg-size-note">{size.refused}, so nothing is sent.</p>}
              {size.unknown && (
                <p className="leg-size-note">
                  Its size comes from <span className="mono">{size.unknown}</span>, known when the leg enters.
                </p>
              )}
              {size.from && (
                <p className="leg-size-note">
                  From the input <span className="mono">{size.from}</span>.
                </p>
              )}
              {size.units !== null && !delta && (
                <p className="leg-size-note">
                  {lotSize
                    ? `Not a whole number of lots of ${formatCount(lotSize)}: the leg is refused at entry.`
                    : "Lots are worked out from the lot size at entry."}
                </p>
              )}
            </li>
          );
        })}
      </ul>
    );
  }

  return (
    <div className="leg-sizes-block">
      <div className="leg-sizes-title">
        <span className="field-label">What each leg sends</span>
        {outline && outline.legs.length > 0 && check?.ok && !stale && (
          <InfoTip label="About leg sizes">
            Read from the code without running it. Strike, expiry and{" "}
            {outline.legs.some((leg) => (leg.option_type?.length ?? 0) > 1) ? "which option" : "price"} are chosen when a
            leg enters.
            {!delta && lotSize === null && " No lot size for this underlying in today's instrument list yet."}
          </InfoTip>
        )}
        {!delta && lotSize !== null && outline && outline.legs.length > 0 && (
          <span className="leg-sizes-lot">
            Lot size {formatCount(lotSize)}
            {found ? ` · ${found}` : ""}
          </span>
        )}
      </div>
      {body}
    </div>
  );
}

function trailText(trail: NonNullable<OutlineLeg["trail"]>): string {
  if (trail.expression) return `set in code (${trail.expression})`;
  const unit = trail.on === "%" ? "%" : " pts";
  return `every ${trail.x ?? 0}${unit} in its favour moves the stop ${trail.y ?? 0}${unit}`;
}

export function TrailSummary({ check, stale }: { check: StrategyCodeCheck | null; stale: boolean }) {
  const legs = (check?.outline?.legs ?? []).map((leg, index) => ({ leg, index })).filter(({ leg }) => leg.trail);
  if (!check?.outline || stale) {
    return <span className="exec-fixed">Set in the code · check to list it</span>;
  }
  if (legs.length === 0) {
    return <span className="exec-fixed">No leg trails its stop</span>;
  }
  return (
    <ul className="trail-list">
      {legs.map(({ leg, index }) => (
        <li key={`${leg.line}-${index}`}>
          <span className="leg-size-name">{legTitle(leg, index)}</span>
          <span>{trailText(leg.trail!)}</span>
        </li>
      ))}
    </ul>
  );
}

function shown(value: unknown): string {
  if (value === undefined || value === null) return "";
  return typeof value === "string" ? value : JSON.stringify(value);
}

function parsedText(input: OutlineInput, text: string): unknown {
  const trimmed = text.trim();
  if (!trimmed) return undefined;
  if (input.kind === "int" || input.kind === "float") return Number(trimmed);
  if (input.kind === "str") return text;
  try {
    return JSON.parse(trimmed) as unknown;
  } catch {
    return undefined;
  }
}

function InputField({
  input,
  value,
  onChange,
  disabled,
}: {
  input: OutlineInput;
  value: unknown;
  onChange: (value: unknown, keep: boolean) => void;
  disabled: boolean;
}) {
  const id = `strategy-input-${input.name}`;
  const [text, setText] = useState(() => shown(value));
  const [seen, setSeen] = useState(() => shown(value));
  const [error, setError] = useState<string | null>(null);
  const current = shown(value);
  if (current !== seen) {
    setSeen(current);
    if (shown(parsedText(input, text)) !== current) {
      setText(current);
      setError(null);
    }
  }
  const placeholder = input.expression ?? (input.default === undefined ? "" : shown(input.default));

  if (input.kind === "bool") {
    const checked = typeof value === "boolean" ? value : Boolean(input.default);
    return (
      <div className="strategy-input strategy-input-bool">
        <Switch
          id={id}
          checked={checked}
          onChange={(next) => onChange(next, next !== input.default)}
          label={input.name}
          description={`Default ${input.default ? "on" : "off"}`}
        />
      </div>
    );
  }

  function change(next: string) {
    setText(next);
    const trimmed = next.trim();
    if (!trimmed) {
      setError(input.required ? "Needed: the class has no default." : null);
      onChange(undefined, false);
      return;
    }
    if (input.kind === "int" || input.kind === "float") {
      const number = Number(trimmed);
      const ok = Number.isFinite(number) && (input.kind === "float" || Number.isInteger(number));
      setError(ok ? null : input.kind === "int" ? "A whole number." : "A number.");
      if (ok) onChange(number, true);
      return;
    }
    if (input.kind === "str") {
      setError(null);
      onChange(next, true);
      return;
    }
    try {
      const parsed: unknown = JSON.parse(trimmed);
      setError(null);
      onChange(parsed, true);
    } catch {
      setError('JSON, e.g. 3, "text", [1, 2] or {"a": 1}.');
    }
  }

  return (
    <div className="field strategy-input">
      <label htmlFor={id} className="mono">
        {input.name}
      </label>
      <input
        id={id}
        value={text}
        disabled={disabled}
        spellCheck={false}
        inputMode={input.kind === "int" ? "numeric" : input.kind === "float" ? "decimal" : undefined}
        placeholder={input.required ? "Required" : placeholder}
        aria-invalid={error ? true : undefined}
        onChange={(event) => change(event.target.value)}
      />
      {error && <p className="field-error">{error}</p>}
    </div>
  );
}

export function StrategyInputs({
  inputs,
  className,
  extra,
  valid,
  onChange,
  error,
}: {
  inputs: OutlineInput[];
  className: string | null;
  extra: Record<string, unknown>;
  valid: boolean;
  onChange: (extra: Record<string, unknown>) => void;
  error?: string;
}) {
  if (inputs.length === 0) return null;
  return (
    <div className="strategy-inputs" role="group" aria-labelledby="strategy-inputs-title">
      <span className="field-label" id="strategy-inputs-title">
        Strategy inputs
      </span>
      <div className="strategy-inputs-grid">
        {[...inputs.filter((item) => item.kind !== "bool"), ...inputs.filter((item) => item.kind === "bool")].map(
          (input) => (
            <InputField
              key={input.name}
              input={input}
              value={extra[input.name]}
              disabled={!valid}
              onChange={(value, keep) => {
                const next = { ...extra };
                if (keep && value !== undefined) next[input.name] = value;
                else delete next[input.name];
                onChange(next);
              }}
            />
          ),
        )}
      </div>
      {error && <p className="field-error">{error}</p>}
      <p className="field-hint">
        {valid
          ? `The keyword arguments of ${className ?? "the class"}.__init__. Empty uses the default in the code.`
          : "Fix the constructor arguments JSON in Advanced parameters to edit these."}
      </p>
    </div>
  );
}
