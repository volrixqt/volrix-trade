"use client";

import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";

import {
  ApiError,
  strategiesApi,
  type Account,
  type GiveUp,
  type LevelsCheck,
  type LevelsFrom,
  type NotFilledThen,
  type OrderRetry,
  type OrderStyle,
  type RetryAs,
  type StrategyCodeCheck,
  type StrategyDetail,
  type StrategyDraft,
  type StrategyIn,
  type StrategyProduct,
  type TradingDaysBy,
} from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { SessionPill } from "./account-status";
import { BrokerMark } from "./broker-mark";
import { FormAlert } from "./form-alert";
import { InfoTip, Segmented, SettingRow } from "./compact-ui";
import { ChevronIcon, CodeIcon } from "./icons";
import { LEVELS_CHECK } from "./leg-format";
import { isLiveKind, ModeBadge } from "./strategy-badges";
import { CodeEditor } from "./strategy-code";
import { timeframeLabel } from "./strategy-list";
import { LegSizes, StrategyInputs, TrailSummary, type SizeRow } from "./strategy-outline";
import { kindFromAccounts, PAPER_BROKER } from "./strategy-status";
import { Button, Notice, Switch } from "./ui";
import { UnderlyingPicker } from "./underlying-picker";

export const TIMEFRAMES = [1, 2, 3, 5, 10, 15, 20, 25, 30, 45, 60, 75, 120, 240];

const SEGMENTS: { value: string; label: string }[] = [
  { value: "", label: "Default for the name" },
  { value: "NSE_FO", label: "NSE F&O" },
  { value: "BSE_FO", label: "BSE F&O" },
  { value: "MCX_FO", label: "MCX" },
  { value: "NSE_EQ", label: "NSE cash" },
];

const DELTA_SEGMENT = "DELTA_FO";
const DELTA_BROKER = "delta";
const DELTA_NAMES = new Set(["BTC", "ETH", "BTCUSD", "ETHUSD"]);
const DELTA_COINS = [
  { value: "BTC", label: "BTC" },
  { value: "ETH", label: "ETH" },
];
const DELTA_PRODUCTS = new Set<StrategyProduct>(["auto", "CARRYFORWARD"]);

type Exchange = "india" | "delta";

const EXCHANGES: { value: Exchange; label: string }[] = [
  { value: "india", label: "India" },
  { value: "delta", label: "Delta (crypto)" },
];

export function isDeltaParams(params: { symbol: string; segment?: string | null }): boolean {
  if (params.segment) return params.segment === DELTA_SEGMENT;
  return DELTA_NAMES.has(params.symbol.trim().toUpperCase());
}

function coinOf(symbol: string): string {
  return symbol.trim().toUpperCase().startsWith("ETH") ? "ETH" : "BTC";
}

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"];

const PRODUCTS: { value: StrategyProduct; label: string }[] = [
  { value: "auto", label: "Automatic" },
  { value: "INTRADAY", label: "Intraday" },
  { value: "CARRYFORWARD", label: "Carry forward" },
  { value: "DELIVERY", label: "Delivery" },
];

const ORDER_TYPES: { value: OrderStyle["type"]; label: string }[] = [
  { value: "MARKET", label: "Market" },
  { value: "LIMIT", label: "Limit" },
];

const NOT_FILLED_THEN: { value: NotFilledThen; label: string }[] = [
  { value: "market", label: "market" },
  { value: "cancel", label: "cancel" },
  { value: "keep", label: "keep open" },
];

const RETRY_AS: { value: RetryAs; label: string }[] = [
  { value: "same", label: "Same order" },
  { value: "market", label: "Market" },
];

const ENTRY_GIVE_UP: { value: GiveUp; label: string }[] = [
  { value: "skip", label: "Leave this account out" },
  { value: "exit_leg", label: "Exit the leg in every account" },
  { value: "stop_account", label: "Stop this account" },
  { value: "squareoff_account", label: "Stop this account and square it off" },
];

const GIVE_UP_TIP =
  "Once the retries run out, an entry can leave this account out of this leg only, exit the leg in every account, stop this account (no new entries from this strategy until you turn it on again under Accounts; its open legs keep their stop-loss and target), or stop it and square it off (its open legs in this strategy exit at market). An exit that runs out of retries needs attention.";

type RetryDraft = { retries: string; after: string; as: RetryAs; then: GiveUp };
type StyleDraft = {
  type: OrderStyle["type"];
  buffer: string;
  buffer_type: OrderStyle["buffer_type"];
  delay: string;
  not_filled: {
    after: string;
    reprice: string;
    then: NotFilledThen;
    chase: string;
    chase_type: OrderStyle["buffer_type"];
  };
  rejected: RetryDraft;
  cancelled: RetryDraft;
};
type AccountDraft = { account_id: number; multiplier: string; leverage: string; enabled: boolean };

type Draft = {
  name: string;
  description: string;
  code: string;
  class_name: string;
  symbol: string;
  symbols: string;
  segment: string;
  timeframe: number;
  intraday: boolean;
  wt_on_pos: boolean;
  trading_days_by: TradingDaysBy;
  weekdays: number[];
  dte: string;
  wait_for_greeks: boolean;
  extra: string;
  product: StrategyProduct;
  entry_order: StyleDraft;
  exit_order: StyleDraft;
  levels_check: LevelsCheck;
  levels_from: LevelsFrom;
  hedge_first: boolean;
  autorun: boolean;
  accounts: AccountDraft[];
};

function defaultStyle(exit: boolean): StyleDraft {
  const retry: RetryDraft = { retries: "0", after: "2", as: "same", then: exit ? "alert" : "skip" };
  return {
    type: "MARKET",
    buffer: "0",
    buffer_type: "%",
    delay: "0",
    not_filled: { after: "10", reprice: "0", then: exit ? "market" : "cancel", chase: "0", chase_type: "%" },
    rejected: { ...retry },
    cancelled: { ...retry },
  };
}

function retryDraft(retry: OrderRetry | undefined, fallback: RetryDraft): RetryDraft {
  if (!retry) return fallback;
  return { retries: String(retry.retries), after: String(retry.after), as: retry.as, then: retry.then };
}

function styleDraft(style: OrderStyle | undefined, exit: boolean): StyleDraft {
  const fallback = defaultStyle(exit);
  if (!style) return fallback;
  return {
    type: style.type,
    buffer: String(style.buffer),
    buffer_type: style.buffer_type,
    delay: String(style.delay ?? 0),
    not_filled: style.not_filled
      ? {
          after: String(style.not_filled.after),
          reprice: String(style.not_filled.reprice),
          then: style.not_filled.then,
          chase: String(style.not_filled.chase ?? 0),
          chase_type: style.not_filled.chase_type ?? "%",
        }
      : fallback.not_filled,
    rejected: retryDraft(style.rejected, fallback.rejected),
    cancelled: retryDraft(style.cancelled, fallback.cancelled),
  };
}

function blank(): Draft {
  return {
    name: "",
    description: "",
    code: "",
    class_name: "",
    symbol: "NIFTY",
    symbols: "",
    segment: "",
    timeframe: 1,
    intraday: true,
    wt_on_pos: true,
    trading_days_by: "all",
    weekdays: [],
    dte: "",
    wait_for_greeks: false,
    extra: "",
    product: "auto",
    entry_order: defaultStyle(false),
    exit_order: defaultStyle(true),
    levels_check: "close",
    levels_from: "close",
    hedge_first: false,
    autorun: true,
    accounts: [],
  };
}

function fromDetail(detail: StrategyDetail): Draft {
  const params = detail.params;
  const extra = params.extra && Object.keys(params.extra).length > 0 ? JSON.stringify(params.extra, null, 2) : "";
  return {
    name: detail.name,
    description: detail.description ?? "",
    code: detail.code,
    class_name: detail.class_name ?? "",
    symbol: params.symbol,
    symbols: (params.symbols ?? []).join(", "),
    segment: params.segment ?? "",
    timeframe: params.timeframe,
    intraday: params.intraday,
    wt_on_pos: params.wt_on_pos,
    trading_days_by: params.trading_days_by,
    weekdays: params.trading_days_by === "days" ? params.trading_days : [],
    dte: params.trading_days_by === "dte" ? params.trading_days.join(", ") : "",
    wait_for_greeks: params.wait_for_greeks,
    extra,
    product: detail.execution.product,
    entry_order: styleDraft(detail.execution.entry_order, false),
    exit_order: styleDraft(detail.execution.exit_order, true),
    levels_check: detail.execution.levels_check,
    levels_from: detail.execution.levels_from ?? "close",
    hedge_first: detail.execution.hedge_first ?? false,
    autorun: detail.autorun ?? true,
    accounts: detail.accounts.map((account) => ({
      account_id: account.account_id,
      multiplier: String(account.multiplier),
      leverage: account.leverage ?? "",
      enabled: account.enabled,
    })),
  };
}

function fromSeed(seed: StrategyDraft): Draft {
  const base = blank();
  const params = seed.params;
  const extra = params?.extra && Object.keys(params.extra).length > 0 ? JSON.stringify(params.extra, null, 2) : "";
  const timeframe = params?.timeframe && TIMEFRAMES.includes(params.timeframe) ? params.timeframe : base.timeframe;
  return {
    ...base,
    name: seed.name,
    description: seed.description,
    code: seed.code ?? "",
    symbol: params?.symbol || base.symbol,
    symbols: (params?.symbols ?? []).join(", "),
    segment: params?.segment ?? "",
    timeframe,
    intraday: params?.intraday ?? base.intraday,
    levels_check: params?.sl_on_high_low ? "tick" : base.levels_check,
    wt_on_pos: params?.wt_on_pos ?? base.wt_on_pos,
    wait_for_greeks: params?.wait_for_greeks ?? base.wait_for_greeks,
    extra,
  };
}

function extraObject(text: string): Record<string, unknown> | null {
  if (!text.trim()) return {};
  try {
    const parsed: unknown = JSON.parse(text);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

function positiveInt(value: string): number | null {
  return /^\d+$/.test(value.trim()) && Number(value) > 0 ? Number(value) : null;
}

function finiteNumber(value: string): number | null {
  const number = Number(value);
  return value.trim() !== "" && Number.isFinite(number) ? number : null;
}

function nonNegative(value: string): number | null {
  const number = Number(value);
  return value.trim() !== "" && Number.isFinite(number) && number >= 0 ? number : null;
}

function intIn(value: string, min: number, max: number): number | null {
  return /^\d+$/.test(value.trim()) && Number(value) >= min && Number(value) <= max ? Number(value) : null;
}

function toRetry(prefix: string, retry: RetryDraft, fallback: RetryDraft, errors: Record<string, string>): OrderRetry {
  const retries = intIn(retry.retries, 0, 5);
  const after = intIn(retry.after, 1, 60);
  if (retries === null) errors[`${prefix}.retries`] = "Enter a whole number of retries from 0 to 5.";
  if (after === null && retries !== 0) errors[`${prefix}.after`] = "Enter whole seconds from 1 to 60.";
  return {
    retries: retries ?? 0,
    after: after ?? Number(fallback.after),
    as: retry.as,
    then: retry.then,
  };
}

function toStyle(prefix: string, style: StyleDraft, exit: boolean, errors: Record<string, string>): OrderStyle {
  const fallback = defaultStyle(exit);
  const limit = style.type === "LIMIT";
  const buffer = finiteNumber(style.buffer);
  const delay = intIn(style.delay, 0, 10);
  const after = intIn(style.not_filled.after, 1, 300);
  const reprice = intIn(style.not_filled.reprice, 0, 20);
  const chase = nonNegative(style.not_filled.chase);
  if (delay === null) errors[`${prefix}.delay`] = "Enter whole seconds from 0 to 10.";
  if (limit) {
    if (buffer === null || (style.buffer_type === "%" && buffer < -50))
      errors[`${prefix}.buffer`] = "Enter a buffer of -50% or more.";
    if (after === null) errors[`${prefix}.not_filled.after`] = "Enter whole seconds from 1 to 300.";
    if (reprice === null) errors[`${prefix}.not_filled.reprice`] = "Enter a whole number from 0 to 20.";
    if (chase === null) errors[`${prefix}.not_filled.chase`] = "Enter a chase of 0 or more.";
    else if (chase > 0 && reprice === 0) errors[`${prefix}.not_filled.chase`] = "Set at least 1 re-price: each chase uses one.";
  }
  return {
    type: style.type,
    buffer: buffer ?? 0,
    buffer_type: style.buffer_type,
    delay: delay ?? 0,
    not_filled: {
      after: after ?? Number(fallback.not_filled.after),
      reprice: reprice ?? 0,
      then: style.not_filled.then,
      chase: limit ? (chase ?? 0) : 0,
      chase_type: style.not_filled.chase_type,
    },
    rejected: toRetry(`${prefix}.rejected`, style.rejected, fallback.rejected, errors),
    cancelled: toRetry(`${prefix}.cancelled`, style.cancelled, fallback.cancelled, errors),
  };
}

const MULTI_CODE = /\bMultiStrategy\b/;

export function usesMultiStrategy(code: string): boolean {
  return MULTI_CODE.test(code);
}

function symbolList(text: string): string[] {
  return [
    ...new Set(
      text
        .split(/[\s,]+/)
        .map((item) => item.trim().toUpperCase())
        .filter(Boolean),
    ),
  ];
}

function toInput(draft: Draft): { body: StrategyIn; errors: Record<string, string> } {
  const errors: Record<string, string> = {};
  const multi = usesMultiStrategy(draft.code);
  const symbols = multi ? symbolList(draft.symbols) : [];
  if (!draft.name.trim()) errors.name = "Give the strategy a name.";
  if (!draft.code.trim()) errors.code = "Paste the strategy code: one class that extends Strategy.";
  if (multi && symbols.length === 0) errors["params.symbols"] = "List the underlyings, e.g. NIFTY, SENSEX.";
  if (!multi && !draft.symbol.trim())
    errors["params.symbol"] = "Enter the underlying, e.g. NIFTY, CRUDEOIL or RELIANCE.";
  let tradingDays: number[] = [];
  if (draft.trading_days_by === "days") {
    tradingDays = [...draft.weekdays].sort();
    if (tradingDays.length === 0) errors["params.trading_days"] = "Pick at least one weekday.";
  }
  if (draft.trading_days_by === "dte") {
    const parts = draft.dte.split(/[\s,]+/).filter(Boolean);
    if (parts.length === 0 || parts.some((part) => !/^\d+$/.test(part))) {
      errors["params.trading_days"] = "List whole numbers of days to expiry, e.g. 0, 1, 2.";
    } else {
      tradingDays = [...new Set(parts.map(Number))].sort((a, b) => a - b);
    }
  }
  let extra: Record<string, unknown> = {};
  if (draft.extra.trim()) {
    try {
      const parsed: unknown = JSON.parse(draft.extra);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("not an object");
      extra = parsed as Record<string, unknown>;
    } catch {
      errors["params.extra"] = 'Write a JSON object, e.g. {"lots": 2, "sl_pct": 30}.';
    }
  }
  const accounts = draft.accounts.map((account, index) => {
    const multiplier = positiveInt(account.multiplier);
    if (multiplier === null) errors[`accounts.${index}.multiplier`] = "Whole number, 1 or more.";
    const leverage = account.leverage.trim().replace(/x$/i, "");
    if (leverage && !/^\d+(\.\d{1,2})?$/.test(leverage)) {
      errors[`accounts.${index}.leverage`] = "A number with at most two decimals, like 10 or 12.5.";
    } else if (leverage && Number(leverage) < 1) {
      errors[`accounts.${index}.leverage`] = "Use a leverage of at least 1x.";
    }
    return {
      account_id: account.account_id,
      multiplier: multiplier ?? 1,
      leverage: leverage || null,
      enabled: account.enabled,
    };
  });
  const body: StrategyIn = {
    name: draft.name.trim(),
    description: draft.description.trim(),
    code: draft.code,
    class_name: draft.class_name.trim() || null,
    params: {
      symbol: symbols[0] ?? draft.symbol.trim().toUpperCase(),
      symbols,
      segment: draft.segment || null,
      timeframe: draft.timeframe,
      intraday: draft.intraday,
      sl_on_high_low: draft.levels_check !== "close",
      wt_on_pos: draft.wt_on_pos,
      trading_days_by: draft.trading_days_by,
      trading_days: tradingDays,
      wait_for_greeks: draft.wait_for_greeks,
      extra,
    },
    execution: {
      product: draft.product,
      entry_order: toStyle("execution.entry_order", draft.entry_order, false, errors),
      exit_order: toStyle("execution.exit_order", draft.exit_order, true, errors),
      sl_order: { enabled: draft.levels_check === "broker" },
      levels_check: draft.levels_check,
      levels_from: draft.levels_from,
      hedge_first: draft.hedge_first,
    },
    accounts,
    autorun: draft.autorun,
  };
  return { body, errors };
}

const LEVELS_CHECKS: LevelsCheck[] = ["close", "tick", "broker"];

const LEVELS_FROM: { value: LevelsFrom; title: string; help: string }[] = [
  {
    value: "close",
    title: "Signal candle close",
    help: "The close of the last closed 1-minute candle when the leg enters; every account exits together.",
  },
  {
    value: "fill",
    title: "Each account's fill",
    help: "Levels differ per account and broker; each account exits on its own.",
  },
];

const ORDER_KEY = /^execution\.(entry|exit)_order\.(delay|rejected|cancelled)/;

const ADVANCED_KEYS = [
  "class_name",
  "params.segment",
  "params.wt_on_pos",
  "params.trading_days_by",
  "params.trading_days",
  "params.wait_for_greeks",
  "params.extra",
];

function shownKey(key: string): boolean {
  return (
    [
      "name",
      "description",
      "code",
      "params.symbol",
      "params.symbols",
      "params.timeframe",
      "params.intraday",
      "execution.product",
      "execution.levels_from",
      "execution.hedge_first",
      "execution.levels_check",
      "params.sl_on_high_low",
      "accounts",
      ...ADVANCED_KEYS,
    ].includes(key) ||
    /^accounts\.\d+\.(multiplier|leverage)$/.test(key) ||
    /^execution\.(entry|exit)_order\.(type|buffer|buffer_type|timeout|delay|not_filled\.(after|reprice|then)|(rejected|cancelled)\.(retries|after|as|then))$/.test(
      key,
    ) ||
    key === "execution.sl_order.enabled"
  );
}

function FieldError({ id, message }: { id?: string; message?: string }) {
  return message ? (
    <p id={id} className="field-error">
      {message}
    </p>
  ) : null;
}

function Card({
  title,
  tip,
  aside,
  children,
  className,
}: {
  title: string;
  tip?: ReactNode;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`ed-card${className ? ` ${className}` : ""}`} aria-label={title}>
      <header className="ed-card-head">
        <h3>{title}</h3>
        {tip && <InfoTip label={`About ${title.toLowerCase()}`}>{tip}</InfoTip>}
        {aside && <span className="ed-card-aside">{aside}</span>}
      </header>
      <div className="ed-card-body">{children}</div>
    </section>
  );
}

function RetryFields({
  id,
  label,
  rule,
  value,
  onChange,
  errors,
  prefix,
  exit,
  limit,
}: {
  id: string;
  label: string;
  rule: string;
  value: RetryDraft;
  onChange: (value: RetryDraft) => void;
  errors: Record<string, string>;
  prefix: string;
  exit: boolean;
  limit: boolean;
}) {
  const error = ["retries", "after", "as", "then"].map((key) => errors[`${prefix}.${key}`]).find(Boolean);
  const none = value.retries.trim() === "0";
  return (
    <div className="exec-side" role="group" aria-label={`${label}: ${rule}`}>
      <span className="exec-side-label">{label}</span>
      <div className="exec-inline">
        <label className="ed-mini">
          <span>Retry</span>
          <input
            id={`${id}-retries`}
            className="ed-num"
            inputMode="numeric"
            value={value.retries}
            aria-invalid={errors[`${prefix}.retries`] ? true : undefined}
            onChange={(event) => onChange({ ...value, retries: event.target.value })}
          />
          <span>×</span>
        </label>
        <label className="ed-mini">
          <span>after</span>
          <input
            id={`${id}-after`}
            className="ed-num"
            inputMode="numeric"
            value={value.after}
            disabled={none}
            aria-invalid={errors[`${prefix}.after`] ? true : undefined}
            onChange={(event) => onChange({ ...value, after: event.target.value })}
          />
          <span>s</span>
        </label>
        {(limit || errors[`${prefix}.as`]) && (
          <label className="ed-mini">
            <span>as</span>
            <select
              id={`${id}-as`}
              value={value.as}
              disabled={none}
              aria-invalid={errors[`${prefix}.as`] ? true : undefined}
              onChange={(event) => onChange({ ...value, as: event.target.value as RetryAs })}
            >
              {RETRY_AS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
        )}
        {exit ? (
          <span className="ed-mini">
            <span>then</span>
            <span className="exec-then">needs attention</span>
          </span>
        ) : (
          <label className="ed-mini">
            <span>then</span>
            <select
              id={`${id}-then`}
              value={value.then}
              aria-invalid={errors[`${prefix}.then`] ? true : undefined}
              onChange={(event) => onChange({ ...value, then: event.target.value as GiveUp })}
            >
              {ENTRY_GIVE_UP.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      <FieldError message={error} />
    </div>
  );
}

function DelayField({
  id,
  label,
  value,
  onChange,
  error,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  error?: string;
}) {
  return (
    <div className="exec-side">
      <span className="exec-side-label">{label}</span>
      <label className="ed-mini">
        <span>Wait</span>
        <input
          id={id}
          className="ed-num"
          inputMode="numeric"
          aria-label={`${label} delay before sending, seconds`}
          value={value}
          aria-invalid={error ? true : undefined}
          onChange={(event) => onChange(event.target.value)}
        />
        <span>s before sending</span>
      </label>
      <FieldError message={error} />
    </div>
  );
}

const THEN_TEXT: Record<NotFilledThen, string> = {
  market: "sends the rest at market",
  cancel: "cancels what's left",
  keep: "keeps it open",
};

function OrderTypeFields({
  id,
  label,
  value,
  onChange,
  errors,
  prefix,
}: {
  id: string;
  label: string;
  value: StyleDraft;
  onChange: (value: StyleDraft) => void;
  errors: Record<string, string>;
  prefix: string;
}) {
  const limit = value.type === "LIMIT";
  const error = errors[`${prefix}.type`] ?? errors[`${prefix}.buffer`] ?? errors[`${prefix}.buffer_type`];
  return (
    <div className="exec-side">
      <span className="exec-side-label">{label}</span>
      <div className="exec-inline">
        <Segmented
          id={id}
          label={`${label} order type`}
          options={ORDER_TYPES}
          value={value.type}
          invalid={Boolean(errors[`${prefix}.type`])}
          onChange={(type) => onChange({ ...value, type })}
        />
        {limit && (
          <>
            <input
              id={`${id}-buffer`}
              className="ed-num"
              inputMode="decimal"
              aria-label={`${label} limit buffer`}
              title="Buffer on the paying side of the best bid or ask (or the last price)"
              value={value.buffer}
              aria-invalid={errors[`${prefix}.buffer`] ? true : undefined}
              onChange={(event) => onChange({ ...value, buffer: event.target.value })}
            />
            <select
              id={`${id}-buffer-type`}
              aria-label={`${label} buffer unit`}
              value={value.buffer_type}
              onChange={(event) => onChange({ ...value, buffer_type: event.target.value as OrderStyle["buffer_type"] })}
            >
              <option value="%">%</option>
              <option value="pts">pts</option>
            </select>
          </>
        )}
      </div>
      <FieldError message={error} />
    </div>
  );
}

function NotFilledFields({
  id,
  label,
  value,
  onChange,
  errors,
  prefix,
}: {
  id: string;
  label: string;
  value: StyleDraft;
  onChange: (value: StyleDraft) => void;
  errors: Record<string, string>;
  prefix: string;
}) {
  const error =
    errors[`${prefix}.not_filled.after`] ??
    errors[`${prefix}.timeout`] ??
    errors[`${prefix}.not_filled.reprice`] ??
    errors[`${prefix}.not_filled.then`] ??
    errors[`${prefix}.not_filled.chase`] ??
    errors[`${prefix}.not_filled.chase_type`];
  if (value.type !== "LIMIT" && !error) {
    return (
      <div className="exec-side">
        <span className="exec-side-label">{label}</span>
        <span className="exec-fixed">Market fills at once. Choose Limit under Order type to set a wait and re-prices.</span>
      </div>
    );
  }
  const set = (changes: Partial<StyleDraft["not_filled"]>) =>
    onChange({ ...value, not_filled: { ...value.not_filled, ...changes } });
  const after = intIn(value.not_filled.after, 1, 300);
  const reprice = intIn(value.not_filled.reprice, 0, 20);
  const chase = nonNegative(value.not_filled.chase);
  const chaseText = chase ? `${chase}${value.not_filled.chase_type === "%" ? " %" : " pts"}` : null;
  return (
    <div className="exec-side" role="group" aria-label={`${label}: if a limit isn't filled`}>
      <span className="exec-side-label">{label}</span>
      <div className="exec-inline">
        <label className="ed-mini">
          <span>Wait</span>
          <input
            id={`${id}-after`}
            className="ed-num"
            inputMode="numeric"
            value={value.not_filled.after}
            aria-invalid={errors[`${prefix}.not_filled.after`] ?? errors[`${prefix}.timeout`] ? true : undefined}
            onChange={(event) => set({ after: event.target.value })}
          />
          <span>s</span>
        </label>
        <label className="ed-mini">
          <span>Re-price</span>
          <input
            id={`${id}-reprice`}
            className="ed-num"
            inputMode="numeric"
            value={value.not_filled.reprice}
            aria-invalid={errors[`${prefix}.not_filled.reprice`] ? true : undefined}
            onChange={(event) => set({ reprice: event.target.value })}
          />
          <span>×</span>
        </label>
        <label className="ed-mini">
          <span>then</span>
          <select
            id={`${id}-then`}
            value={value.not_filled.then}
            aria-invalid={errors[`${prefix}.not_filled.then`] ? true : undefined}
            onChange={(event) => set({ then: event.target.value as NotFilledThen })}
          >
            {NOT_FILLED_THEN.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <label className="ed-mini" title="Re-price at once, without waiting out the seconds, when the price runs this far past the limit. Each chase uses one re-price; 0 is off.">
          <span>chase at</span>
          <input
            id={`${id}-chase`}
            className="ed-num"
            inputMode="decimal"
            value={value.not_filled.chase}
            aria-label={`${label}: chase when the price moves this far past the limit`}
            aria-invalid={errors[`${prefix}.not_filled.chase`] ? true : undefined}
            onChange={(event) => set({ chase: event.target.value })}
          />
          <select
            id={`${id}-chase-type`}
            aria-label={`${label} chase unit`}
            value={value.not_filled.chase_type}
            onChange={(event) => set({ chase_type: event.target.value as OrderStyle["buffer_type"] })}
          >
            <option value="%">%</option>
            <option value="pts">pts</option>
          </select>
        </label>
      </div>
      <FieldError message={error} />
      {after !== null && reprice !== null && reprice > 0 && (
        <p className="ed-hint">
          Moves the limit {reprice}× every {after} s
          {chaseText ? `, or at once when the price runs ${chaseText} past it` : ""}, then{" "}
          {THEN_TEXT[value.not_filled.then]}.
        </p>
      )}
    </div>
  );
}

function MoreRulesFields({
  draft,
  errors,
  update,
}: {
  draft: { entry_order: StyleDraft; exit_order: StyleDraft };
  errors: Record<string, string>;
  update: (changes: { entry_order?: StyleDraft; exit_order?: StyleDraft }) => void;
}) {
  const sides = [
    { key: "entry_order", label: "Entry", value: draft.entry_order, exit: false },
    { key: "exit_order", label: "Exit", value: draft.exit_order, exit: true },
  ] as const;
  const set = (key: (typeof sides)[number]["key"], value: StyleDraft) => update({ [key]: value });
  return (
    <div className="ed-more-body">
      <SettingRow label="Delay" tip="Seconds to wait before an order is sent. Retries are sent without it." wide>
        <div className="exec-sides">
          {sides.map((side) => (
            <DelayField
              key={side.key}
              id={`strategy-${side.label.toLowerCase()}-rules-delay`}
              label={side.label}
              value={side.value.delay}
              error={errors[`execution.${side.key}.delay`]}
              onChange={(delay) => set(side.key, { ...side.value, delay })}
            />
          ))}
        </div>
      </SettingRow>
      {(
        [
          ["rejected", "If rejected", `When the broker rejects the order. ${GIVE_UP_TIP}`],
          [
            "cancelled",
            "Cancelled outside",
            `When the order is cancelled outside Volrix (at the broker's site or app). ${GIVE_UP_TIP}`,
          ],
        ] as const
      ).map(([rule, title, tip]) => (
        <SettingRow key={rule} label={title} tip={tip} wide>
          <div className="exec-sides">
            {sides.map((side) => (
              <RetryFields
                key={side.key}
                id={`strategy-${side.label.toLowerCase()}-rules-${rule}`}
                label={side.label}
                rule={title.toLowerCase()}
                value={side.value[rule]}
                onChange={(next) => set(side.key, { ...side.value, [rule]: next })}
                errors={errors}
                prefix={`execution.${side.key}.${rule}`}
                exit={side.exit}
                limit={side.value.type === "LIMIT"}
              />
            ))}
          </div>
        </SettingRow>
      ))}
    </div>
  );
}

function CheckResult({
  check,
  draft,
  onJump,
  onFill,
  disabled,
}: {
  check: StrategyCodeCheck;
  draft: Draft;
  onJump: (line: number) => void;
  onFill: (changes: Partial<Draft>) => void;
  disabled: boolean;
}) {
  const detected = check.detected ?? {};
  const changes: Partial<Draft> = {};
  const labels: string[] = [];
  if (
    detected.symbols &&
    detected.symbols.length > 0 &&
    detected.symbols.join(", ") !== symbolList(draft.symbols).join(", ")
  ) {
    changes.symbols = detected.symbols.join(", ");
    labels.push(`underlyings ${detected.symbols.join(", ")}`);
  } else if (!detected.multi && detected.symbol && detected.symbol.toUpperCase() !== draft.symbol.toUpperCase()) {
    changes.symbol = detected.symbol.toUpperCase();
    labels.push(`underlying ${detected.symbol}`);
  }
  if (detected.timeframe && TIMEFRAMES.includes(detected.timeframe) && detected.timeframe !== draft.timeframe) {
    changes.timeframe = detected.timeframe;
    labels.push(`timeframe ${timeframeLabel(detected.timeframe)}`);
  }
  if (typeof detected.intraday === "boolean" && detected.intraday !== draft.intraday) {
    changes.intraday = detected.intraday;
    labels.push(detected.intraday ? "intraday" : "positional");
  }
  if (detected.sl_on_high_low === true && draft.levels_check === "close") {
    changes.levels_check = "tick";
    labels.push("stop-loss and target checked on every tick");
  } else if (detected.sl_on_high_low === false && draft.levels_check !== "close") {
    changes.levels_check = "close";
    labels.push("stop-loss and target checked on candle close");
  }
  if (detected.class_name && detected.class_name !== draft.class_name && check.classes.length > 1) {
    changes.class_name = detected.class_name;
    labels.push(`class ${detected.class_name}`);
  }

  return (
    <div className="check-result" aria-live="polite">
      {check.ok ? (
        <p className="text-success">
          Code checks. Runs class <span className="mono">{check.class_name}</span>
          {check.classes.length > 1 && <span className="muted"> (found {check.classes.join(", ")})</span>}.
        </p>
      ) : (
        <p className="text-danger">The code doesn&apos;t check.</p>
      )}
      {(check.errors.length > 0 || check.warnings.length > 0) && (
        <ul className="message-list">
          {check.errors.map((message) => {
            const match = /^Line (\d+):/.exec(message);
            return (
              <li key={`e-${message}`} className="message-error">
                <span aria-hidden="true">●</span>
                {match ? (
                  <>
                    <button type="button" className="link-button" onClick={() => onJump(Number(match[1]))}>
                      Line {match[1]}
                    </button>
                    {message.slice(match[0].length)}
                  </>
                ) : (
                  message
                )}
              </li>
            );
          })}
          {check.warnings.map((message) => (
            <li key={`w-${message}`} className="message-warning">
              <span aria-hidden="true">●</span> {message}
            </li>
          ))}
        </ul>
      )}
      {labels.length > 0 && (
        <div className="check-detected">
          <span>The code&apos;s run call sets {labels.join(", ")}.</span>
          <Button size="sm" onClick={() => onFill(changes)} disabled={disabled}>
            Use these
          </Button>
        </div>
      )}
    </div>
  );
}

function moreRulesSet(style: StyleDraft, exit: boolean): boolean {
  const fallback = defaultStyle(exit);
  return (
    style.delay.trim() !== "0" ||
    JSON.stringify(style.rejected) !== JSON.stringify(fallback.rejected) ||
    JSON.stringify(style.cancelled) !== JSON.stringify(fallback.cancelled)
  );
}

type CheckState = { result: StrategyCodeCheck; code: string; className: string };

export function StrategyEditor({
  initial,
  seed,
  locked = false,
  onSaved,
  onCreated,
}: {
  initial?: StrategyDetail;
  seed?: StrategyDraft;
  locked?: boolean;
  onSaved?: (detail: StrategyDetail) => void;
  onCreated?: () => void;
}) {
  const router = useRouter();
  const accounts = useApi<Account[]>("/accounts");
  const [draft, setDraft] = useState<Draft>(() => (initial ? fromDetail(initial) : seed ? fromSeed(seed) : blank()));
  const [first] = useState(() => ({ code: draft.code, className: draft.class_name.trim() }));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [checked, setChecked] = useState<CheckState | null>(null);
  const [checking, setChecking] = useState(false);
  const [checkFailure, setCheckFailure] = useState<string | null>(null);
  const [jump, setJump] = useState<{ line: number; seq: number } | null>(null);
  const [confirmLive, setConfirmLive] = useState<AccountDraft[] | null>(null);
  const [accountsTouched, setAccountsTouched] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [codeOpen, setCodeOpen] = useState(() => !initial);
  const [ordersOpen, setOrdersOpen] = useState(
    () => moreRulesSet(draft.entry_order, false) || moreRulesSet(draft.exit_order, true),
  );
  const [deleting, setDeleting] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleteFailure, setDeleteFailure] = useState<string | null>(null);

  const accountById = useMemo(
    () => new Map((accounts.data ?? []).map((account) => [account.id, account])),
    [accounts.data],
  );
  const delta = isDeltaParams(draft);
  const multi = usesMultiStrategy(draft.code);
  const fits = (broker: string) => broker === PAPER_BROKER || (broker === DELTA_BROKER) === delta;
  const paperAccount = (accounts.data ?? []).find((account) => account.broker === PAPER_BROKER);
  const draftAccounts: AccountDraft[] =
    !initial && !accountsTouched && draft.accounts.length === 0 && paperAccount && fits(paperAccount.broker)
      ? [{ account_id: paperAccount.id, multiplier: "1", leverage: "", enabled: true }]
      : draft.accounts;
  const kindFor = (list: AccountDraft[]) =>
    kindFromAccounts(
      list.map((item) => ({ broker: accountById.get(item.account_id)?.broker ?? null, enabled: item.enabled })),
    );
  const kind = kindFor(draftAccounts);
  const chosen = new Set(draftAccounts.map((account) => account.account_id));
  const others = (accounts.data ?? []).filter((account) => !chosen.has(account.id) && fits(account.broker));
  const misfits = draftAccounts
    .map((item) => accountById.get(item.account_id))
    .filter((account): account is Account => account !== undefined && !fits(account.broker));
  const products = delta ? PRODUCTS.filter((product) => DELTA_PRODUCTS.has(product.value)) : PRODUCTS;
  const enabledAccounts = draftAccounts.filter((account) => account.enabled);
  const notLoggedIn = enabledAccounts.filter((account) => accountById.get(account.account_id)?.session.status !== "active");

  function update(changes: Partial<Draft>) {
    setDraft((current) => ({ ...current, ...changes }));
    setDirty(true);
    setSaved(false);
    const keys = Object.keys(changes).flatMap((key) =>
      key === "weekdays" || key === "dte" ? ["params.trading_days"] : [key, `params.${key}`, `execution.${key}`],
    );
    setErrors((current) => {
      const next = { ...current };
      for (const key of Object.keys(next))
        if (keys.some((item) => key === item || key.startsWith(`${item}.`))) delete next[key];
      return next;
    });
  }

  function switchExchange(exchange: Exchange) {
    if ((exchange === "delta") === delta) return;
    if (exchange === "delta") {
      update({
        symbol: "BTC",
        segment: DELTA_SEGMENT,
        product: DELTA_PRODUCTS.has(draft.product) ? draft.product : "auto",
      });
    } else {
      update({ symbol: "NIFTY", segment: "" });
    }
  }

  function setAccounts(next: AccountDraft[]) {
    setAccountsTouched(true);
    if (!isLiveKind(kind) && isLiveKind(kindFor(next))) {
      setConfirmLive(next);
      return;
    }
    setConfirmLive(null);
    update({ accounts: next });
  }

  function updateAccount(index: number, changes: Partial<AccountDraft>) {
    setAccounts(draftAccounts.map((account, at) => (at === index ? { ...account, ...changes } : account)));
  }

  useEffect(() => {
    if (!first.code.trim()) return;
    let active = true;
    strategiesApi.check({ code: first.code, class_name: first.className || null }).then(
      (result) => {
        if (!active) return;
        setChecked((current) => current ?? { result, ...first });
        if (result.ok && !initial) setCodeOpen(false);
      },
      () => undefined,
    );
    return () => {
      active = false;
    };
  }, [first, initial]);

  async function runCheck() {
    setChecking(true);
    setCheckFailure(null);
    const code = draft.code;
    const className = draft.class_name.trim();
    try {
      const result = await strategiesApi.check({ code, class_name: className || null });
      setChecked({ result, code, className });
      if (result.ok && !initial) setCodeOpen(false);
    } catch (error) {
      setChecked(null);
      setCheckFailure(error instanceof ApiError ? error.message : "Couldn't check the code.");
    } finally {
      setChecking(false);
    }
  }

  const fresh = checked !== null && checked.code === draft.code && checked.className === draft.class_name.trim();
  const check = fresh ? checked.result : null;
  const extra = extraObject(draft.extra);
  const showArguments = draft.extra.trim() !== "" || !check?.outline || check.outline.inputs.length > 0;
  const sizeRows: SizeRow[] = enabledAccounts.map((item) => ({
    key: String(item.account_id),
    label: accountById.get(item.account_id)?.label ?? `Account #${item.account_id}`,
    multiplier: positiveInt(item.multiplier) ?? 1,
  }));

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    setSaved(false);
    const { body, errors: found } = toInput({ ...draft, accounts: draftAccounts });
    const relevant = locked
      ? Object.fromEntries(Object.entries(found).filter(([key]) => key === "name" || key === "description"))
      : found;
    setErrors(relevant);
    if (Object.keys(relevant).length > 0) {
      if (Object.keys(relevant).some((key) => ADVANCED_KEYS.includes(key))) setAdvancedOpen(true);
      if (Object.keys(relevant).some((key) => ORDER_KEY.test(key))) setOrdersOpen(true);
      setFailure("Check the highlighted fields.");
      return;
    }
    setSaving(true);
    try {
      if (initial) {
        const { autorun, ...rest } = body;
        const kept = locked ? { name: body.name, description: body.description } : rest;
        const payload: Partial<StrategyIn> = autorun === (initial.autorun ?? true) ? kept : { ...kept, autorun };
        const detail = await strategiesApi.update(initial.id, payload);
        setDraft(fromDetail(detail));
        setDirty(false);
        setSaved(true);
        onSaved?.(detail);
      } else {
        const created = await strategiesApi.create(body);
        setDirty(false);
        onCreated?.();
        router.push(`/strategies/${created.id}`);
      }
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      const fields = apiError?.fields ?? {};
      setErrors(fields);
      if (Object.keys(fields).some((key) => ADVANCED_KEYS.includes(key))) setAdvancedOpen(true);
      if (Object.keys(fields).some((key) => ORDER_KEY.test(key))) setOrdersOpen(true);
      setFailure(apiError?.message ?? "Couldn't save the strategy.");
    } finally {
      setSaving(false);
    }
  }

  async function remove() {
    if (!initial) return;
    setDeleting(true);
    setDeleteFailure(null);
    try {
      await strategiesApi.remove(initial.id);
      router.push("/strategies");
    } catch (error) {
      setDeleteFailure(error instanceof ApiError ? error.message : "Couldn't delete the strategy.");
      setDeleting(false);
    }
  }

  const otherErrors = Object.entries(errors).filter(([key]) => !shownKey(key));
  const accountsError = errors.accounts;
  const live = isLiveKind(kind);
  const lineCount = draft.code === "" ? 0 : draft.code.split("\n").length;
  const shownCheck = check ?? (!dirty && initial ? initial.check : null);
  const codeStatus: { tone: "ok" | "bad" | "idle"; text: string } = !draft.code.trim()
    ? { tone: "idle", text: "No code yet" }
    : checking
      ? { tone: "idle", text: "Checking…" }
      : shownCheck
        ? shownCheck.ok
          ? { tone: "ok", text: "Checks" }
          : { tone: "bad", text: `${shownCheck.errors.length || 1} error${shownCheck.errors.length === 1 ? "" : "s"}` }
        : checked !== null && !fresh
          ? { tone: "idle", text: "Changed · check again" }
          : { tone: "idle", text: "Not checked" };
  const className = check?.class_name ?? (draft.class_name.trim() || initial?.class_name || null);
  const showCode = codeOpen || Boolean(errors.code);

  return (
    <form className="strategy-editor" onSubmit={submit} noValidate aria-label="Code and settings">
      {locked && (
        <p className="ed-locked" role="status">
          Running: only the name and description can change. Stop it to edit the rest.
        </p>
      )}

      {failure && (
        <FormAlert>
          {failure}
          {otherErrors.map(([key, message]) => (
            <span key={key} className="form-alert-line">
              {key}: {message}
            </span>
          ))}
        </FormAlert>
      )}

      <div className="ed-name">
        <div className="ed-field">
          <label htmlFor="strategy-name">Name</label>
          <input
            id="strategy-name"
            maxLength={80}
            value={draft.name}
            placeholder="Short straddle"
            aria-invalid={errors.name ? true : undefined}
            aria-describedby={errors.name ? "strategy-name-error" : undefined}
            onChange={(event) => update({ name: event.target.value })}
          />
          <FieldError id="strategy-name-error" message={errors.name} />
        </div>
        <div className="ed-field ed-field-wide">
          <label htmlFor="strategy-description">Description</label>
          <input
            id="strategy-description"
            maxLength={2000}
            value={draft.description}
            placeholder="Optional"
            onChange={(event) => update({ description: event.target.value })}
          />
          <FieldError message={errors.description} />
        </div>
        <ModeBadge kind={kind} />
      </div>

      <section className="ed-code" data-open={showCode || undefined} aria-label="Code">
        <div className="ed-code-head">
          <button
            type="button"
            className="ed-code-toggle"
            aria-expanded={showCode}
            aria-controls="strategy-code-body"
            onClick={() => setCodeOpen(!showCode)}
          >
            <ChevronIcon size={14} />
            <CodeIcon size={15} />
            <span className="ed-code-title">Code</span>
          </button>
          <span className="ed-code-summary">
            {className && <span className="mono">{className}</span>}
            <span>{lineCount} line{lineCount === 1 ? "" : "s"}</span>
            <span className="ed-code-status" data-tone={codeStatus.tone}>
              {codeStatus.text}
            </span>
          </span>
          <span className="ed-code-tools">
            <InfoTip label="About the code">
              Paste your strategy class. Its imports work unchanged.
            </InfoTip>
            <Button size="sm" variant="ghost" onClick={() => void runCheck()} busy={checking} busyLabel="Checking…" disabled={!draft.code.trim()}>
              Check
            </Button>
            {!showCode && (
              <Button size="sm" onClick={() => setCodeOpen(true)}>
                {locked ? "View code" : "Edit code"}
              </Button>
            )}
          </span>
        </div>
        {showCode && (
          <div className="ed-code-body" id="strategy-code-body">
            <CodeEditor
              id="strategy-code"
              value={draft.code}
              onChange={(code) => update({ code })}
              readOnly={locked}
              invalid={Boolean(errors.code)}
              describedBy={errors.code ? "strategy-code-error" : undefined}
              jump={jump}
            />
            <FieldError id="strategy-code-error" message={errors.code} />
          </div>
        )}
        {checkFailure && <p className="field-error ed-code-note">{checkFailure}</p>}
        {check && (showCode || !check.ok || check.warnings.length > 0) && (
          <CheckResult
            check={check}
            draft={draft}
            disabled={locked}
            onJump={(line) => {
              setCodeOpen(true);
              setJump({ line, seq: (jump?.seq ?? 0) + 1 });
            }}
            onFill={(changes) => update(changes)}
          />
        )}
        {!check && initial && !initial.check.ok && initial.check.errors.length > 0 && !dirty && (
          <ul className="message-list ed-code-note">
            {initial.check.errors.map((message) => (
              <li key={message} className="message-error">
                <span aria-hidden="true">●</span> {message}
              </li>
            ))}
          </ul>
        )}
      </section>

      <fieldset className="editor-fieldset ed-grid" disabled={locked}>
        <Card title="Market" tip="The defaults passed to your class when it runs." className="ed-market">
          <SettingRow label="Exchange">
            <Segmented
              id="strategy-exchange"
              label="Exchange"
              options={EXCHANGES}
              value={delta ? "delta" : "india"}
              onChange={switchExchange}
            />
          </SettingRow>
          <SettingRow
            label={multi && !delta ? "Underlyings" : "Underlying"}
            htmlFor={multi && !delta ? "strategy-symbols" : "strategy-symbol"}
            tip={
              delta
                ? "BTC and ETH options and perpetuals on Delta Exchange India, round the clock. Prices and P&L in USD; one contract is 0.001 BTC or 0.01 ETH."
                : multi
                  ? "MultiStrategy: a comma-separated list, the first is the primary."
                  : "Indices, F&O stocks and MCX commodities from today's instrument lists."
            }
            error={errors["params.symbol"] ?? errors["params.symbols"]}
          >
            {multi && !delta ? (
              <UnderlyingPicker
                id="strategy-symbols"
                multiple
                values={symbolList(draft.symbols)}
                invalid={Boolean(errors["params.symbols"])}
                onChange={(picked) => update({ symbols: picked.map((item) => item.symbol).join(", ") })}
              />
            ) : delta ? (
              <Segmented
                id="strategy-symbol"
                label="Coin"
                options={DELTA_COINS}
                value={coinOf(draft.symbol)}
                invalid={Boolean(errors["params.symbol"])}
                onChange={(symbol) => update({ symbol, segment: DELTA_SEGMENT })}
              />
            ) : (
              <UnderlyingPicker
                id="strategy-symbol"
                values={draft.symbol ? [draft.symbol] : []}
                invalid={Boolean(errors["params.symbol"])}
                onChange={(picked) => {
                  const choice = picked[0];
                  if (choice) update({ symbol: choice.symbol, segment: choice.segment });
                }}
              />
            )}
          </SettingRow>
          <SettingRow
            label="Timeframe"
            htmlFor="strategy-timeframe"
            tip="onCandleClose runs when each candle of this timeframe closes."
            error={errors["params.timeframe"]}
          >
            <select
              id="strategy-timeframe"
              value={draft.timeframe}
              aria-invalid={errors["params.timeframe"] ? true : undefined}
              onChange={(event) => update({ timeframe: Number(event.target.value) })}
            >
              {TIMEFRAMES.map((minutes) => (
                <option key={minutes} value={minutes}>
                  {minutes >= 60 ? timeframeLabel(minutes) : `${minutes} min`}
                </option>
              ))}
            </select>
          </SettingRow>
          <SettingRow
            label="Holding"
            tip={
              draft.intraday
                ? delta
                  ? "Every leg exits at midnight IST, the end of Delta's day; the strategy starts again the next day."
                  : "Every leg exits at the session end; the strategy starts again the next trading day."
                : "Legs are carried overnight until the strategy, a stop or target, or the expiry cutoff exits them."
            }
            error={errors["params.intraday"]}
          >
            <Segmented
              id="strategy-intraday"
              label="Holding"
              options={[
                { value: "intraday", label: "Intraday" },
                { value: "positional", label: "Positional" },
              ]}
              value={draft.intraday ? "intraday" : "positional"}
              onChange={(value) => update({ intraday: value === "intraday" })}
            />
          </SettingRow>

          {check?.outline && check.outline.inputs.length > 0 && (
            <StrategyInputs
              inputs={check.outline.inputs}
              className={check.outline.class_name}
              extra={extra ?? {}}
              valid={extra !== null}
              error={errors["params.extra"]}
              onChange={(next) => update({ extra: Object.keys(next).length > 0 ? JSON.stringify(next, null, 2) : "" })}
            />
          )}

          <details
            className="ed-more"
            open={advancedOpen}
            onToggle={(event) => setAdvancedOpen((event.target as HTMLDetailsElement).open)}
          >
            <summary>Advanced</summary>
            <div className="ed-more-body">
              {!delta && (
                <SettingRow
                  label="Segment"
                  htmlFor="strategy-segment"
                  tip="Only matters when a name exists in several, e.g. a stock in NSE cash and F&O."
                  error={errors["params.segment"]}
                >
                  <select id="strategy-segment" value={draft.segment} onChange={(event) => update({ segment: event.target.value })}>
                    {SEGMENTS.map((segment) => (
                      <option key={segment.value} value={segment.value}>
                        {segment.label}
                      </option>
                    ))}
                  </select>
                </SettingRow>
              )}
              <SettingRow label="Class" htmlFor="strategy-class" error={errors.class_name}>
                <input
                  id="strategy-class"
                  value={draft.class_name}
                  placeholder="Found automatically"
                  spellCheck={false}
                  aria-invalid={errors.class_name ? true : undefined}
                  onChange={(event) => update({ class_name: event.target.value })}
                />
              </SettingRow>
              <SettingRow
                label="Trading days"
                tip="Days to expiry: 0 is expiry day. The strategy only runs on the chosen days."
                error={errors["params.trading_days"] ?? errors["params.trading_days_by"]}
              >
                <div className="ed-stack">
                  <Segmented
                    label="Trading days"
                    options={[
                      { value: "all", label: "Every day" },
                      { value: "days", label: "Weekdays" },
                      { value: "dte", label: "Days to expiry" },
                    ]}
                    value={draft.trading_days_by}
                    onChange={(value: TradingDaysBy) => update({ trading_days_by: value })}
                  />
                  {draft.trading_days_by === "days" && (
                    <div className="filter-chips" role="group" aria-label="Weekdays">
                      {WEEKDAYS.map((label, day) => (
                        <button
                          key={label}
                          type="button"
                          className="filter-chip"
                          aria-pressed={draft.weekdays.includes(day)}
                          onClick={() =>
                            update({
                              weekdays: draft.weekdays.includes(day)
                                ? draft.weekdays.filter((item) => item !== day)
                                : [...draft.weekdays, day],
                            })
                          }
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  )}
                  {draft.trading_days_by === "dte" && (
                    <input
                      id="strategy-dte"
                      aria-label="Trading days to the nearest expiry"
                      value={draft.dte}
                      placeholder="0, 1, 2"
                      inputMode="numeric"
                      aria-invalid={errors["params.trading_days"] ? true : undefined}
                      onChange={(event) => update({ dte: event.target.value })}
                    />
                  )}
                </div>
              </SettingRow>
              <SettingRow
                label="WTonPos"
                tip={
                  <>
                    Positional strategies only. <strong>On</strong>: legs still waiting for their
                    entry trigger stay armed into the next trading day, and the strategy doesn&apos;t run{" "}
                    <code>init()</code> again while any are waiting (as when it holds a position). <strong>Off</strong>:
                    waiting legs are cancelled at the day change, and with nothing held the day starts fresh with{" "}
                    <code>init()</code>. An intraday strategy starts every day with <code>init()</code> either way.
                  </>
                }
              >
                <Switch
                  id="strategy-wt-on-pos"
                  checked={draft.wt_on_pos}
                  onChange={(checked) => update({ wt_on_pos: checked })}
                  label={
                    draft.intraday
                      ? "No effect: intraday"
                      : draft.wt_on_pos
                        ? "Waiting legs carry over to the next day"
                        : "Waiting legs end with the day"
                  }
                />
              </SettingRow>
              {showArguments && (
                <SettingRow
                  label="Inputs as JSON"
                  htmlFor="strategy-extra"
                  tip={
                    <>
                      The values your class&apos;s <code>__init__</code> takes, e.g. <code>{'{"lots": 2}'}</code> sets{" "}
                      <code>lots=2</code>. Strategy inputs above edit the same values; use this only to paste or copy them
                      all at once.
                    </>
                  }
                  error={errors["params.extra"]}
                  wide
                >
                  <textarea
                    id="strategy-extra"
                    className="plain-textarea mono"
                    rows={2}
                    spellCheck={false}
                    value={draft.extra}
                    placeholder='{"lots": 2}'
                    aria-invalid={errors["params.extra"] ? true : undefined}
                    onChange={(event) => update({ extra: event.target.value })}
                  />
                </SettingRow>
              )}
            </div>
          </details>
        </Card>

        <Card
          title="Where it trades"
          tip={
            "Each order goes to every enabled account: the strategy's lots × the account's multiplier. The Paper account simulates fills at the live bid, ask or last traded price; any other account trades real money."
          }
        >
          <SettingRow label="Autorun" tip="Applies once you press Start; it never starts the strategy by itself. On: it keeps running every run day of its schedule until you stop it. Off: it runs one session, then stops by itself.">
            <Switch
              id="strategy-autorun"
              checked={draft.autorun}
              onChange={(checked) => update({ autorun: checked })}
              label={draft.autorun ? "Every trading day" : "One session, then stop"}
            />
          </SettingRow>
          <div className="ed-accounts">
            <div className="ed-accounts-head">
              <span>Accounts</span>
              <ModeBadge kind={kind} />
            </div>
            {accounts.error && <Notice tone="danger">{accounts.error.message}</Notice>}
            {accounts.data && !accounts.data.some((account) => account.broker !== PAPER_BROKER) && (
              <p className="ed-hint">No broker account yet. Add one under Connections to trade live.</p>
            )}
            {draftAccounts.length > 0 && (
              <ul className="ed-account-list">
                {draftAccounts.map((item, index) => {
                  const account = accountById.get(item.account_id);
                  const error = errors[`accounts.${index}.multiplier`] ?? errors[`accounts.${index}.leverage`];
                  const leverageError = errors[`accounts.${index}.leverage`];
                  return (
                    <li key={item.account_id} data-disabled={!item.enabled || undefined}>
                      {account && <BrokerMark broker={account.broker} size="sm" />}
                      <span className="ed-account-name" title={account?.broker_name ?? "Removed account"}>
                        {account?.label ?? `Account #${item.account_id}`}
                      </span>
                      {account && <SessionPill account={account} />}
                      <label className="ed-mini" title="Lots per strategy lot">
                        <span>×</span>
                        <input
                          id={`strategy-account-${item.account_id}-multiplier`}
                          className="ed-num"
                          inputMode="numeric"
                          value={item.multiplier}
                          aria-label={`Multiplier for ${account?.label ?? item.account_id}`}
                          aria-invalid={error ? true : undefined}
                          onChange={(event) => updateAccount(index, { multiplier: event.target.value })}
                        />
                      </label>
                      {account?.broker === "delta" && (
                        <input
                          id={`strategy-account-${item.account_id}-leverage`}
                          className="ed-num ed-lev"
                          inputMode="decimal"
                          value={item.leverage}
                          placeholder="Lev."
                          aria-label={`Leverage for ${account.label} (perpetuals only)`}
                          aria-invalid={leverageError ? true : undefined}
                          title={
                            leverageError ??
                            "Leverage for BTCUSD/ETHUSD perpetuals in this account. Empty uses the account's setting; capped at it. Options never use it."
                          }
                          onChange={(event) => updateAccount(index, { leverage: event.target.value })}
                        />
                      )}
                      <button
                        type="button"
                        role="switch"
                        aria-checked={item.enabled}
                        className="switch"
                        title={item.enabled ? "Takes entries" : "Takes no new entries"}
                        aria-label={`${item.enabled ? "Disable" : "Enable"} ${account?.label ?? "account"}`}
                        onClick={() => updateAccount(index, { enabled: !item.enabled })}
                      >
                        <span className="switch-thumb" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        className="icon-act"
                        title="Remove"
                        aria-label={`Remove ${account?.label ?? "account"}`}
                        onClick={() => setAccounts(draftAccounts.filter((_, at) => at !== index))}
                      >
                        ×
                      </button>
                      {error && <span className="field-error ed-account-error">{error}</span>}
                    </li>
                  );
                })}
              </ul>
            )}
            {others.length > 0 && (
              <div className="ed-account-add" role="group" aria-label="Add an account">
                {others.map((account) => (
                  <button
                    key={account.id}
                    type="button"
                    className="ed-chip"
                    onClick={() =>
                      setAccounts([...draftAccounts, { account_id: account.id, multiplier: "1", leverage: "", enabled: true }])
                    }
                  >
                    <BrokerMark broker={account.broker} size="sm" />
                    <span>+ {account.label}</span>
                  </button>
                ))}
              </div>
            )}
            {misfits.length > 0 && (
              <p className="field-error">
                {misfits.map((account) => account.label).join(", ")}:{" "}
                {delta ? "not Delta Exchange; a BTC or ETH strategy trades only there." : "Delta Exchange trades only BTC and ETH strategies."} Remove{" "}
                {misfits.length === 1 ? "it" : "them"}.
              </p>
            )}
            <FieldError message={accountsError} />
            {confirmLive && (
              <div className="ed-confirm" role="alertdialog" aria-labelledby="strategy-live-title">
                <p id="strategy-live-title">
                  <strong>Trade real money?</strong> Every entry and exit goes to each enabled account × its multiplier.
                </p>
                <div className="button-row">
                  <Button size="sm" variant="ghost" onClick={() => setConfirmLive(null)} data-autofocus="">
                    Stay on paper
                  </Button>
                  <Button
                    size="sm"
                    variant="danger"
                    onClick={() => {
                      update({ accounts: confirmLive });
                      setConfirmLive(null);
                    }}
                  >
                    Trade live
                  </Button>
                </div>
              </div>
            )}
            {enabledAccounts.length === 0 && (
              <p className="field-error">Enable at least one account: the Paper account or a broker account.</p>
            )}
            {live && notLoggedIn.length > 0 && (
              <p className="ed-hint text-warning">
                {notLoggedIn.map((item) => accountById.get(item.account_id)?.label ?? `#${item.account_id}`).join(", ")}{" "}
                not logged in: it can&apos;t start live yet.
              </p>
            )}
          </div>
          <LegSizes
            hasCode={Boolean(draft.code.trim())}
            check={check}
            checking={checking}
            stale={checked !== null && !fresh}
            onCheck={() => void runCheck()}
            symbol={multi && !delta ? (symbolList(draft.symbols)[0] ?? draft.symbol) : draft.symbol}
            segment={draft.segment}
            delta={delta}
            extra={extra ?? {}}
            rows={sizeRows}
          />
        </Card>

        <Card title="Execution" tip="How each order is sent. The defaults suit most strategies." className="ed-exec">
          <SettingRow
            label="Product"
            htmlFor="strategy-product"
            tip={
              delta
                ? "Delta Exchange has no intraday or delivery product: automatic means carry forward."
                : "Automatic: intraday for an intraday strategy, otherwise carry forward for F&O and MCX, delivery for cash."
            }
            error={errors["execution.product"]}
          >
            <select
              id="strategy-product"
              value={draft.product}
              aria-invalid={errors["execution.product"] ? true : undefined}
              onChange={(event) => update({ product: event.target.value as StrategyProduct })}
            >
              {products.map((product) => (
                <option key={product.value} value={product.value}>
                  {product.label}
                </option>
              ))}
            </select>
          </SettingRow>
          <SettingRow
            label="Stop and target from"
            tip={
              <>
                Stop-loss, target and trailing are worked out from this price. <strong>Signal candle close</strong>: the close
                of the leg&apos;s last closed 1-minute candle when it enters (the candle the strategy decided on); every account
                exits together. <strong>Each account&apos;s fill</strong>: levels differ per account; each exits on its own.
              </>
            }
            error={errors["execution.levels_from"]}
          >
            <Segmented
              label="Stop and target from"
              options={LEVELS_FROM.map((choice) => ({ value: choice.value, label: choice.title, hint: choice.help }))}
              value={draft.levels_from}
              invalid={Boolean(errors["execution.levels_from"])}
              onChange={(levels_from) => update({ levels_from })}
            />
          </SettingRow>
          <SettingRow
            label="Hedge first"
            tip="When the strategy enters several legs at once, the BUY legs go first and each SELL leg waits in an account until that account's BUY legs fill (at most 2 s), so the broker gives the hedge margin benefit. Legs entered one at a time, or all on one side, go out as before."
            error={errors["execution.hedge_first"]}
          >
            <Switch
              id="strategy-hedge-first"
              checked={draft.hedge_first}
              onChange={(hedge_first) => update({ hedge_first })}
              label={draft.hedge_first ? "BUY legs before SELL legs" : "All legs together"}
            />
          </SettingRow>
          <SettingRow
            label="Order type"
            tip="Market fills at once. Limit is priced from the best bid or ask (or the last price) plus the buffer, on the side that pays, and may wait. A negative buffer places the limit away from the market (a passive order) and lets the not-filled rule re-price, chase or go to market."
            wide
          >
            <div className="exec-sides">
              <OrderTypeFields
                id="strategy-entry-order"
                label="Entry"
                value={draft.entry_order}
                onChange={(entry_order) => update({ entry_order })}
                errors={errors}
                prefix="execution.entry_order"
              />
              <OrderTypeFields
                id="strategy-exit-order"
                label="Exit"
                value={draft.exit_order}
                onChange={(exit_order) => update({ exit_order })}
                errors={errors}
                prefix="execution.exit_order"
              />
            </div>
          </SettingRow>
          <SettingRow
            label="SL & target check"
            tip={
              <>
                <strong>Candle close</strong>: checked when each 1-minute candle closes. <strong>Every tick</strong>:
                checked on every price. <strong>At the broker</strong>: a stop order rests at your broker (stop-limit
                with the exit buffer for a limit exit; stop-market for a market exit where the exchange takes one) and
                the broker triggers it; the target is checked on every price, and so is the stop while no stop order is
                working. Stops on the underlying are always checked on its candle close.
              </>
            }
            error={
              errors["execution.levels_check"] ??
              errors["params.sl_on_high_low"] ??
              errors["execution.sl_order.enabled"]
            }
          >
            <div className="ed-stack">
              <Segmented
                id="strategy-levels-check"
                label="When stop-loss and target are checked"
                options={LEVELS_CHECKS.map((value) => ({
                  value,
                  label: LEVELS_CHECK[value].label,
                  hint: LEVELS_CHECK[value].help,
                }))}
                value={draft.levels_check}
                invalid={Boolean(errors["execution.levels_check"])}
                onChange={(levels_check) => update({ levels_check })}
              />
              <p className="ed-hint">{LEVELS_CHECK[draft.levels_check].help}</p>
            </div>
          </SettingRow>
          <SettingRow label="Trailing" tip="Each leg's trailing comes from the code (trailSL); the stop moves here and at the broker.">
            <TrailSummary check={check} stale={!fresh} />
          </SettingRow>
          <SettingRow
            label="Limit not filled"
            tip="Wait, move the limit with the market (every wait, or at once when the price runs the chase past it), then go to market, cancel or keep it."
            wide
          >
            <div className="exec-sides">
              <NotFilledFields
                id="strategy-entry-not-filled"
                label="Entry"
                value={draft.entry_order}
                onChange={(entry_order) => update({ entry_order })}
                errors={errors}
                prefix="execution.entry_order"
              />
              <NotFilledFields
                id="strategy-exit-not-filled"
                label="Exit"
                value={draft.exit_order}
                onChange={(exit_order) => update({ exit_order })}
                errors={errors}
                prefix="execution.exit_order"
              />
            </div>
          </SettingRow>

          <details className="ed-more" open={ordersOpen} onToggle={(event) => setOrdersOpen((event.target as HTMLDetailsElement).open)}>
            <summary>
              Delay and retries
              <InfoTip label="About delay and retries">
                A delay before sending, and retries after a rejection or a cancel outside Volrix. The delay doesn&apos;t apply
                to retries.
              </InfoTip>
            </summary>
            <MoreRulesFields draft={draft} errors={errors} update={update} />
          </details>
        </Card>
      </fieldset>

      <footer className="editor-footer ed-footer">
        <span className="estimate" aria-live="polite">
          {saved ? <span className="text-success">Saved</span> : dirty ? "Unsaved changes" : ""}
        </span>
        <div className="button-row">
          {initial &&
            (confirmDelete ? (
              <>
                <span className="ed-hint">Removes code, settings, runs and logs. Not while running or with open legs.</span>
                <Button variant="ghost" onClick={() => setConfirmDelete(false)} disabled={deleting}>
                  Keep
                </Button>
                <Button variant="danger" onClick={() => void remove()} busy={deleting} busyLabel="Deleting…">
                  Delete {initial.name}
                </Button>
              </>
            ) : (
              <Button variant="ghost" onClick={() => setConfirmDelete(true)} disabled={locked}>
                Delete…
              </Button>
            ))}
          <Button variant="primary" type="submit" busy={saving} busyLabel="Saving…">
            {initial ? (locked ? "Save name and description" : "Save changes") : "Create strategy"}
          </Button>
        </div>
      </footer>
      {deleteFailure && <FormAlert>{deleteFailure}</FormAlert>}
    </form>
  );
}
