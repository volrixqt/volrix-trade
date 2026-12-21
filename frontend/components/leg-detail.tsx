"use client";

import { Fragment, useState, type ReactNode } from "react";

import type { LegAccount, LegDetail, LegEvent, LegOrder, LegOut, LegRow, Order } from "@/lib/api";
import {
  currencySign,
  formatClock,
  formatClockFull,
  formatCount,
  formatIstMoment,
  formatPrice,
  isTodayIst,
  msToIso,
  type Currency,
} from "@/lib/format";
import { parentSentAs, sentAs } from "@/lib/protection";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";

import { BrokerMark } from "./broker-mark";
import { BrokerReason } from "./broker-reason";
import { RetryIcon } from "./icons";
import {
  type LegUnit,
  accountExitText,
  accountLevelsText,
  coinsText,
  describeReentry,
  describeRule,
  describeTrail,
  describeWait,
  legCurrency,
  legUnit,
  LEVELS_CHECK,
  legLevelsCheck,
  levelsFromFill,
  lotsText,
  slRules,
  targetRules,
} from "./leg-format";
import { STATUS } from "./orders";
import { Pnl } from "./strategy-badges";
import { Notice, Skeleton, StatusPill, type Tone } from "./ui";

const DETAIL_POLL_MS = 2_000;

export function Clock({ value, className }: { value: string | number | null | undefined; className?: string }) {
  if (value === null || value === undefined) return null;
  return (
    <time
      className={className ?? "clock"}
      dateTime={typeof value === "number" ? (msToIso(value) ?? undefined) : value}
      title={formatClockFull(value)}
    >
      {formatClock(value)}
    </time>
  );
}

type Chip = { text: string; title: string; tone?: "warn" };

function shortRule(on: string, value: number, currency: Currency): string {
  switch (on) {
    case "%":
      return `${value}% entry`;
    case "val":
      return `${value} pts`;
    case "fix":
      return `@ ${formatPrice(value)}`;
    case "mtm":
      return `MTM ${currencySign(currency)}${formatPrice(Math.abs(value)).replace(/\.00$/, "")}`;
    case "spot_%":
      return `U ${value}%`;
    case "spot_fix":
      return `U ${value} pts`;
    case "spot_val":
      return `U @ ${formatPrice(value)}`;
    default:
      return `${on} ${value}`;
  }
}

function shortOrder(style: LegOut["execution"]["entry_order"] | undefined): string {
  if (!style) return "—";
  return style.type === "MARKET" ? "mkt" : `lmt ±${style.buffer}${style.buffer_type === "%" ? "%" : ""}`;
}

const NOT_FILLED_THEN: Record<string, string> = { market: "market", cancel: "cancel", keep: "keep open" };

function orderStyle(style: LegOut["execution"]["entry_order"] | undefined): string {
  if (!style) return "—";
  const parts = [
    style.type === "MARKET" ? "market" : `limit ±${style.buffer}${style.buffer_type === "%" ? "%" : " pts"}`,
  ];
  if (style.type === "LIMIT") {
    const after = style.not_filled?.after ?? style.timeout;
    if (after !== undefined) parts.push(`${after}s`);
    if (style.not_filled?.reprice) parts.push(`re-price ${style.not_filled.reprice}×`);
    if (style.not_filled?.chase)
      parts.push(`chase at ${style.not_filled.chase}${style.not_filled.chase_type === "pts" ? " pts" : "%"}`);
    if (style.not_filled?.then) parts.push(`then ${NOT_FILLED_THEN[style.not_filled.then]}`);
  }
  if (style.delay) parts.push(`delay ${style.delay}s`);
  if (style.rejected?.retries) parts.push(`${style.rejected.retries}× retry if rejected`);
  if (style.cancelled?.retries) parts.push(`${style.cancelled.retries}× retry if cancelled`);
  return parts.join(", ");
}

function safetyChip(leg: LegOut): Chip | null {
  const exits = [
    { name: "expiry", at: msToIso(leg.expiry_exit_at_ms) },
    { name: "session", at: msToIso(leg.session_exit_at_ms) },
  ].filter((item): item is { name: string; at: string } => item.at !== null);
  if (exits.length === 0) return null;
  const first = [...exits].sort((a, b) => Date.parse(a.at) - Date.parse(b.at))[0];
  const when = formatIstMoment(first.at);
  return {
    text: `Exit ${isTodayIst(first.at) ? when.replace(/^Today /, "") : when}`,
    title: `Safety exits: ${exits.map((item) => `${item.name} ${formatIstMoment(item.at)}`).join(" · ")}`,
  };
}

export function ruleChips(leg: LegOut): { on: Chip[]; off: string[] } {
  const currency = legCurrency(leg);
  const on: Chip[] = [];
  const off: string[] = [];
  const sl = slRules(leg.sl);
  const targets = targetRules(leg.target);
  if (sl.length) {
    on.push({
      text: `SL ${shortRule(sl[0].SLon, sl[0].SLvalue, currency)}${sl.length > 1 ? ` +${sl.length - 1}` : ""}`,
      title: `Stop-loss: ${sl.map((rule) => describeRule(rule.SLon, rule.SLvalue, currency)).join("; ")}`,
    });
  } else off.push("Stop-loss");
  if (targets.length) {
    on.push({
      text: `TG ${shortRule(targets[0].targetOn, targets[0].targetValue, currency)}${targets.length > 1 ? ` +${targets.length - 1}` : ""}`,
      title: `Target: ${targets.map((rule) => describeRule(rule.targetOn, rule.targetValue, currency)).join("; ")}`,
    });
  } else off.push("Target");
  if (leg.trail?.isTrailSL) {
    const unit = leg.trail.trailSLon === "%" ? "%" : "";
    on.push({
      text: `Trail ${leg.trail.trailSL_X ?? 0}/${leg.trail.trailSL_Y ?? 0}${unit}`,
      title: `Trailing: ${describeTrail(leg.trail)}`,
    });
  } else off.push("Trailing");
  const reSl = leg.reentry_sl?.isReEntry;
  const reTg = leg.reentry_tg?.isReEntry;
  if (reSl || reTg) {
    const parts = [
      reSl ? `SL ${leg.reentry_sl.reEntryMaxNo ?? 0}` : null,
      reTg ? `TG ${leg.reentry_tg.reEntryMaxNo ?? 0}` : null,
    ].filter(Boolean);
    on.push({
      text: leg.reentry_frozen ? "Re-entry stopped" : `Re-entry ${parts.join(" · ")}`,
      title: `Re-entry after SL: ${describeReentry(leg.reentry_sl, leg.reentry_frozen)}\nRe-entry after target: ${describeReentry(leg.reentry_tg, leg.reentry_frozen)}`,
      tone: leg.reentry_frozen ? "warn" : undefined,
    });
  } else off.push("Re-entry");
  if (leg.wait?.isWT) {
    const value = leg.wait.wtVal ?? 0;
    const up = (leg.wait.wtOn ?? "").endsWith("up");
    const fixed = (leg.wait.wtOn ?? "").startsWith("Fix");
    const pct = (leg.wait.wtOn ?? "").startsWith("%");
    on.push({
      text: `Wait ${up ? "↑" : "↓"} ${fixed ? formatPrice(value) : `${value}${pct ? "%" : " pts"}`}`,
      title: `Wait: ${describeWait(leg.wait)}`,
    });
  } else off.push("Wait");
  const check = LEVELS_CHECK[legLevelsCheck(leg)];
  on.push({ text: `SL/TG: ${check.label}`, title: `Stop-loss and target: ${check.label}. ${check.help}` });
  if (leg.squareoff === "all") on.push({ text: "SL/TG exits all", title: "A stop or target exits every leg" });
  else if (Array.isArray(leg.squareoff) && leg.squareoff.length)
    on.push({
      text: `SL/TG exits ${leg.squareoff.length} linked`,
      title: `A stop or target also exits ${leg.squareoff.join(", ")}`,
    });
  const safety = safetyChip(leg);
  if (safety) on.push(safety);
  on.push({
    text: `${leg.execution.product} · ${shortOrder(leg.execution.entry_order)}/${shortOrder(leg.execution.exit_order)}`,
    title: `Orders: in ${orderStyle(leg.execution.entry_order)} · out ${orderStyle(leg.execution.exit_order)}`,
  });
  if (levelsFromFill(leg))
    on.push({ text: "Levels per fill", title: "Each account's stop and target come from its own fill" });
  else if (leg.levels_base !== null && leg.levels_base !== undefined)
    on.push({
      text: `Levels from ${formatPrice(leg.levels_base)}`,
      title: "Stop-loss, target and trailing come from the close of the last closed 1-minute candle when the leg entered",
    });
  if (currency === "USD")
    on.push({ text: `1 ct = ${coinsText(leg, 1)}`, title: "Contract size; prices and P&L in USD" });
  return { on, off };
}

const KEY_RULES = ["Stop-loss:", "Target:", "Trailing:", "Safety exits:", "Re-entry after", "Wait:"];

function RuleList({ leg }: { leg: LegOut }) {
  const { on, off } = ruleChips(leg);
  const [more, setMore] = useState(false);
  const key = on.filter((chip) => chip.tone || KEY_RULES.some((prefix) => chip.title.startsWith(prefix)));
  const rest = on.filter((chip) => !key.includes(chip));
  const hidden = rest.length + (off.length > 0 ? 1 : 0);
  return (
    <>
      <ul className="ld-rule-list" aria-label="Rules">
        {key.map((chip) => (
          <li key={chip.text} className="ld-rule" data-tone={chip.tone} title={chip.title}>
            {chip.text}
          </li>
        ))}
        {more &&
          rest.map((chip) => (
            <li key={chip.text} className="ld-rule" data-extra="" title={chip.title}>
              {chip.text}
            </li>
          ))}
        {more && off.length > 0 && (
          <li className="ld-rule" data-extra="" title="Rules this leg doesn't use">
            Off: {off.join(", ").toLowerCase()}
          </li>
        )}
      </ul>
      {hidden > 0 && (
        <button type="button" className="ld-rules-more" aria-expanded={more} onClick={() => setMore(!more)}>
          {more ? "Fewer" : `+${hidden} more`}
        </button>
      )}
    </>
  );
}

type Kind =
  "add" | "in" | "out" | "closed" | "sl" | "target" | "trail" | "edit" | "note" | "account" | "alert" | "archive";

const KIND: Record<string, { icon: Kind; tone?: "danger" | "success" | "muted" | "info" }> = {
  added: { icon: "add", tone: "info" },
  entry: { icon: "in", tone: "info" },
  exit: { icon: "out" },
  closed: { icon: "closed", tone: "muted" },
  sl: { icon: "sl", tone: "danger" },
  target: { icon: "target", tone: "success" },
  trail: { icon: "trail" },
  modified: { icon: "edit" },
  note: { icon: "note", tone: "muted" },
  account: { icon: "account" },
  failed: { icon: "alert", tone: "danger" },
  attention: { icon: "alert", tone: "danger" },
  archived: { icon: "archive", tone: "muted" },
};

const GLYPH: Record<Kind, ReactNode> = {
  add: <path d="M6 2.5v7M2.5 6h7" />,
  in: <path d="M3 3l6 6M9 4.5V9H4.5" />,
  out: <path d="M9 3L3 9M3 4.5V3h6v6" />,
  closed: <path d="M2.8 6.2l2.2 2.2 4.2-4.6" />,
  sl: <path d="M6 1.8l3.6 1.4v2.6c0 2.2-1.6 3.6-3.6 4.4-2-.8-3.6-2.2-3.6-4.4V3.2z" />,
  target: (
    <>
      <circle cx="6" cy="6" r="3.8" />
      <circle cx="6" cy="6" r="1.2" />
    </>
  ),
  trail: <path d="M2.5 8.5l2.5-2.5 2 2 2.5-4M7.5 4h2v2" />,
  edit: <path d="M7.8 2.6l1.6 1.6L4.6 9H3V7.4z" />,
  note: <path d="M6 5.4v3.2M6 3.4v.1" />,
  account: (
    <>
      <circle cx="6" cy="4.2" r="1.8" />
      <path d="M2.8 9.6c.4-1.6 1.7-2.4 3.2-2.4s2.8.8 3.2 2.4" />
    </>
  ),
  alert: <path d="M6 2.6v4.2M6 9v.1" />,
  archive: <path d="M2.5 3.5h7v1.6h-7zM3.2 5.1V9h5.6V5.1M5 6.6h2" />,
};

function money(text: string): string {
  return text.replace(/^-/, "−").replace(/\.00$/, "");
}

const INTENT_ID = /\s*\blg\.[\w]+\.[\w]+\.\d+\b/g;

function firstClause(text: string): string {
  const clause = text.replace(INTENT_ID, "").split(/;\s|\.\s/)[0].replace(/\.$/, "");
  return clause.length > 110 ? `${clause.slice(0, 108).trimEnd()}…` : clause;
}

function seconds(text: string): string {
  const value = Number(text);
  return Number.isFinite(value) ? `${Math.round(value)} s` : `${text} s`;
}

function capital(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function labelled(event: LegEvent, leg: Pick<LegOut, "accounts">): string {
  return event.message.replace(
    /\bAccount (\d+)\b/g,
    (text, id: string) => leg.accounts.find((account) => account.account_id === Number(id))?.label ?? text,
  );
}

function eventAccount(event: LegEvent, leg: Pick<LegOut, "accounts">): LegAccount | undefined {
  const message = labelled(event, leg);
  return leg.accounts.find((account) => message.startsWith(`${account.label}: `));
}

export function eventPhrase(event: LegEvent, leg: Pick<LegOut, "accounts">, grouped = false): string {
  let message = labelled(event, leg);
  const who = leg.accounts.find((account) => message.startsWith(`${account.label}: `));
  if (who && (grouped || leg.accounts.length === 1)) {
    while (message.startsWith(`${who.label}: `)) message = message.slice(who.label.length + 2);
  }
  const prefix = who && !grouped && leg.accounts.length > 1 ? `${who.label} · ` : "";
  if (event.kind === "added") {
    const entered = /Entered (BUY|SELL) ([\d.,]+ \w+) of \S+ at ([\d.,]+)( \(reference\))?/.exec(message);
    const what = /\((?:Buy|Sell) (.+?) at [\d:]+\)/.exec(message);
    if (entered)
      return `Added · ${entered[1]} ${entered[2]}${what ? ` ${what[1]}` : ""} @ ${entered[3]}${entered[4] ? " ref" : ""}`;
  }
  if (event.kind === "entry") {
    const fill = /filled ([\d.,]+) of ([\d.,]+) \w+ at an average of ([\d.,]+)/.exec(message);
    if (fill) return `${prefix}Filled ${fill[1] === fill[2] ? "" : `${fill[1]}/${fill[2]} @ `}${fill[3]}`;
  }
  if (event.kind === "closed") {
    const pnl = /realised P&L ([^\s;]+?)\.?(?:$|;|\s)/.exec(message);
    if (pnl) return `${prefix}Closed · ${money(pnl[1])}`;
  }
  if (event.kind === "exit") {
    const clause = firstClause(message)
      .replace(/^strategy\s+/i, "")
      .replace(/\s*\((.*?)\)/, (_, inner: string) => ` · ${inner.toLowerCase().replace(/ exit$/, "")}`);
    return `${prefix}${capital(clause)}`;
  }
  const resting = /stop order \S+ is pending at the broker: trigger (\d[\d,]*(?:\.\d+)?)(?:, limit (\d[\d,]*(?:\.\d+)?))?/i.exec(message);
  if (resting) return `${prefix}Stop order resting at the broker · trg ${resting[1]}${resting[2] ? ` lmt ${resting[2]}` : ""}`;
  const stale = /^No price for (\S+) for ([\d.]+) s/.exec(message);
  if (stale) return `${prefix}No price for ${stale[1]} for ${seconds(stale[2])} · stop and target checks paused`;
  const back = /^Prices for (\S+) are back after ([\d.]+) s/.exec(message);
  if (back) return `${prefix}Prices for ${back[1]} back after ${seconds(back[2])}`;
  if (event.kind === "sl")
    return `${prefix}SL hit${/at ([\d.,]+)/.exec(message) ? ` @ ${/at ([\d.,]+)/.exec(message)?.[1]}` : ""}`;
  if (event.kind === "target")
    return `${prefix}Target hit${/at ([\d.,]+)/.exec(message) ? ` @ ${/at ([\d.,]+)/.exec(message)?.[1]}` : ""}`;
  return `${prefix}${capital(firstClause(message))}`;
}

const RECENT_EVENTS = 3;

function Activity({ events, leg }: { events: LegEvent[]; leg: LegOut }) {
  if (events.length === 0) return <p className="ld-empty">No events yet.</p>;
  if (leg.accounts.length <= 1) return <Timeline events={events} leg={leg} />;
  const own = new Map<number, LegEvent[]>();
  const shared: LegEvent[] = [];
  for (const event of events) {
    const account = eventAccount(event, leg);
    if (!account) shared.push(event);
    else own.set(account.account_id, [...(own.get(account.account_id) ?? []), event]);
  }
  return (
    <div className="ld-acc-orders" aria-label="Activity per account">
      {shared.length > 0 && (
        <div className="ld-acc-orders-group">
          <p className="ld-acc-orders-head">Leg</p>
          <Timeline events={shared} leg={leg} grouped label="Leg events" />
        </div>
      )}
      {leg.accounts
        .filter((account) => own.has(account.account_id))
        .map((account) => (
          <div key={account.account_id} className="ld-acc-orders-group">
            <p className="ld-acc-orders-head">
              {account.broker && <BrokerMark broker={account.broker} size="sm" />}
              {account.label}
            </p>
            <Timeline
              events={own.get(account.account_id) ?? []}
              leg={leg}
              grouped
              label={`Events in ${account.label}`}
            />
          </div>
        ))}
    </div>
  );
}

function Timeline({
  events,
  leg,
  grouped = false,
  label = "Events",
}: {
  events: LegEvent[];
  leg: LegOut;
  grouped?: boolean;
  label?: string;
}) {
  const [all, setAll] = useState(false);
  if (events.length === 0) return <p className="ld-empty">No events yet.</p>;
  const ordered = [...events].sort((a, b) => Date.parse(a.at) - Date.parse(b.at)).slice(-40);
  const shown = all ? ordered : ordered.slice(-RECENT_EVENTS);
  return (
    <>
      <ol className="ld-timeline" aria-label={label}>
        {shown.map((event, index) => {
          const kind = KIND[event.kind] ?? { icon: "note" as Kind, tone: "muted" as const };
          return (
            <li key={`${event.at}-${index}`} data-tone={kind.tone} title={`${event.kind}: ${event.message}`}>
              <Clock value={event.at} />
              <span className="ld-ev-icon" aria-hidden="true">
                <svg
                  viewBox="0 0 12 12"
                  width="10"
                  height="10"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  {GLYPH[kind.icon]}
                </svg>
              </span>
              <span className="ld-ev-text">{eventPhrase(event, leg, grouped)}</span>
            </li>
          );
        })}
      </ol>
      {ordered.length > RECENT_EVENTS && (
        <button type="button" className="ld-rules-more" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? "Latest only" : `All ${ordered.length} events`}
        </button>
      )}
    </>
  );
}

const STOP_STATE: Partial<Record<NonNullable<LegAccount["stop_state"]>, string>> = {
  placing: "stop placing",
  working: "stop at broker",
  chasing: "stop chasing",
  watching: "stop watched here",
};

function orderStatus(order: LegOrder): { tone: Tone; label: string } {
  if (order.status === "SCHEDULED") return { tone: "info", label: "Scheduled" };
  return STATUS[order.status as keyof typeof STATUS] ?? { tone: "neutral", label: order.status };
}

function orderType(order: LegOrder, engine?: Order): string {
  const sent = engine
    ? parentSentAs(engine)
    : sentAs(
        {
          order_type: order.order_type,
          price: order.price === null ? null : String(order.price),
          protection: order.protection == null ? null : String(order.protection),
        },
        null,
      );
  if (sent) return sent.charAt(0).toLowerCase() + sent.slice(1);
  return `${order.order_type.toLowerCase()}${order.price !== null ? ` @ ${formatPrice(order.price)}` : ""}`;
}

function orderTitle(order: LegOrder, unit: LegUnit, engine?: Order): string {
  const kind = order.kind === "stop" ? "Stop" : order.kind === "entry" ? "Entry" : "Exit";
  return [
    `${kind} ${order.side} ${lotsText(order.lots, unit)} ${orderType(order, engine)} · ${orderStatus(order).label}`,
    `  ${order.intent_id}`,
    `  sent ${formatClock(order.sent_at)}${order.updated_at && order.updated_at !== order.sent_at ? ` · updated ${formatClock(order.updated_at)}` : ""}`,
  ].join("\n");
}

function OrderLine({ order, unit, engine }: { order: LegOrder; unit: LegUnit; engine?: Order }) {
  const reason = order.reason ?? engine?.reason ?? null;
  const status = orderStatus(order);
  const sendAt = typeof order.send_at === "number" ? new Date(order.send_at).toISOString() : order.send_at;
  const stop = order.kind === "stop";
  const extras = [
    order.status === "SCHEDULED" && sendAt ? `sends ${formatClock(sendAt)}` : null,
    (order.attempt ?? 1) > 1 ? `attempt ${order.attempt}` : null,
    (order.modifies ?? 0) > 0 ? `re-priced ${order.modifies}×` : null,
    engine?.broker_status ? `broker ${engine.broker_status}` : null,
  ].filter(Boolean);
  const tip = [
    orderTitle(order, unit, engine),
    ...extras.map((extra) => `  ${extra}`),
  ].join("\n");
  return (
    <li className="ld-order" title={tip}>
      <Clock value={order.sent_at} />
      <span className={order.side === "BUY" ? "lt-side lt-buy" : "lt-side lt-sell"}>
        {order.side === "BUY" ? "B" : "S"}
      </span>
      <span>
        {stop ? "Stop" : order.kind === "entry" ? "Entry" : "Exit"} {lotsText(order.lots, unit)}{" "}
        {stop ? (
          <>
            trg {formatPrice(order.trigger_price)} lmt {formatPrice(order.price)}
          </>
        ) : (
          <>{orderType(order, engine)}</>
        )}
      </span>
      <StatusPill tone={status.tone}>{status.label}</StatusPill>
      {order.filled > 0 && (
        <span className="muted">
          {formatCount(order.filled)} @ {formatPrice(order.average_price)}
        </span>
      )}
      {reason && status.tone === "danger" && (
        <span className="ld-reason">
          <BrokerReason text={reason} />
        </span>
      )}
    </li>
  );
}

function AccountOrders({ leg, engine }: { leg: LegOut; engine: Map<string, Order> }) {
  const unit = legUnit(leg);
  const withOrders = leg.accounts.filter((account) => account.orders.length > 0);
  if (withOrders.length === 0) return <p className="ld-empty">No orders yet.</p>;
  return (
    <div className="ld-acc-orders" aria-label="Orders per account">
      {withOrders.map((account) => (
        <div key={account.account_id} className="ld-acc-orders-group">
          <p className="ld-acc-orders-head">
            {account.broker && <BrokerMark broker={account.broker} size="sm" />}
            {account.label}
          </p>
          <ul className="ld-orders" aria-label={`Orders in ${account.label}`}>
            {account.orders.map((order) => (
              <OrderLine key={order.intent_id} order={order} unit={unit} engine={engine.get(order.intent_id)} />
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

function SingleOrders({ leg, engine }: { leg: LegOut; engine: Map<string, Order> }) {
  const account = leg.accounts[0];
  const unit = legUnit(leg);
  if (!account) return <p className="ld-empty">No account.</p>;
  return (
    <>
      {account.error && (
        <p className="field-error">
          <BrokerReason text={account.error} lead="Broker: " />
        </p>
      )}
      {account.orders.length === 0 ? (
        <p className="ld-empty">No orders yet.</p>
      ) : (
        <ul className="ld-orders" aria-label={`Orders in ${account.label}`}>
          {account.orders.map((order) => (
            <OrderLine key={order.intent_id} order={order} unit={unit} engine={engine.get(order.intent_id)} />
          ))}
        </ul>
      )}
    </>
  );
}

function SingleHead({ leg }: { leg: LegOut }) {
  const account = leg.accounts[0];
  if (!account) return null;
  const note = [
    account.stop_state ? STOP_STATE[account.stop_state] : undefined,
    account.stopped ? "closed by its stop order" : null,
    levelsFromFill(leg) && !account.stopped ? accountExitText(account) : null,
    levelsFromFill(leg) && account.levels ? accountLevelsText(account.levels) : null,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <span className="ld-section-tools">
      <span className="ld-section-who" title={`${account.label} · ${account.multiplier}×`}>
        {account.broker && <BrokerMark broker={account.broker} size="sm" />}
        {account.label}
        {note && <span className="muted"> · {note}</span>}
      </span>
    </span>
  );
}

function scopeDetail(detail: LegDetail, accountIds: number[]): LegDetail {
  const keep = new Set(accountIds);
  const others = detail.accounts.filter((account) => !keep.has(account.account_id));
  if (others.length === 0) return detail;
  const prefixes = others.flatMap((account) => [`${account.label}: `, `Account ${account.account_id}: `]);
  return {
    ...detail,
    accounts: detail.accounts.filter((account) => keep.has(account.account_id)),
    orders: detail.orders.filter((order) => keep.has(order.account_id)),
    events: detail.events.filter((event) => !prefixes.some((prefix) => event.message.startsWith(prefix))),
  };
}

export function LegDetailPanel({ leg, accountRows = true }: { leg: LegRow; accountRows?: boolean }) {
  const detail = useApi<LegDetail>(`/legs/${encodeURIComponent(leg.uid)}`);
  usePolling(detail.reload, leg.final ? null : DETAIL_POLL_MS);
  const current = detail.data
    ? scopeDetail(
        detail.data,
        leg.accounts.map((account) => account.account_id),
      )
    : undefined;
  const engine = new Map((current?.orders ?? []).map((order) => [order.intent_id, order]));

  if (!current) {
    return (
      <div className="ld">
        {detail.error ? (
          <Notice tone="warning">Couldn&apos;t load the leg: {detail.error.message}</Notice>
        ) : (
          <Skeleton lines={2} />
        )}
      </div>
    );
  }
  const blocked = leg.final ? leg.reenter_blocked : null;
  const reference = current.final && current.pnl === null;
  const single = accountRows && current.accounts.length <= 1;
  return (
    <div className="ld" onClick={(event) => event.stopPropagation()}>
      {current.attention && (
        <Notice tone="danger">
          An exit was rejected or an account holds lots with nothing pending: exit it again, or mark it closed.
        </Notice>
      )}
      <div className="ld-sections">
        <section className="ld-section ld-section-rules" aria-label="Rules">
          <h4 className="ld-section-title">Rules</h4>
          <RuleList leg={current} />
          <p className="ld-meta">
            <span title={`Reference entry price, and the underlying then · leg ${current.uid}`}>
              ref {formatPrice(current.entry_price)}
              {current.entry_spot !== null && <> · spot {formatPrice(current.entry_spot)}</>}
            </span>
            {reference && (
              <span title="Booked on the reference prices">
                booked <Pnl value={current.booked_pnl} currency={legCurrency(current)} />
              </span>
            )}
            {blocked && (
              <span
                className="ld-blocked"
                role="img"
                aria-label={`Re-enter isn't available: ${blocked}`}
                title={`Re-enter isn't available: ${blocked}`}
              >
                <RetryIcon size={13} />
              </span>
            )}
          </p>
        </section>
        <section className="ld-section" aria-label="Orders">
          <div className="ld-section-head">
            <h4 className="ld-section-title">Orders</h4>
            {single && <SingleHead leg={current} />}
          </div>
          {single ? (
            <SingleOrders leg={current} engine={engine} />
          ) : (
            <AccountOrders leg={current} engine={engine} />
          )}
        </section>
        <section className="ld-section" aria-label="Activity">
          <h4 className="ld-section-title">Activity</h4>
          <Activity events={current.events} leg={current} />
        </section>
      </div>
    </div>
  );
}
