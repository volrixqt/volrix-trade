"use client";

import { useEffect, useRef, useState, type FormEvent, type ReactNode, type RefObject } from "react";

import { ApiError, legsApi, type LegAccount, type LegOut, type LegRisk, type LegRow, type LegRowAccount } from "@/lib/api";
import { formatPrice } from "@/lib/format";

import { Popover } from "./compact-ui";
import { ExitIcon, MoreIcon, StopLossIcon, TargetIcon } from "./icons";
import { held, legCurrency, legUnit, lotsText, ruleTypes, slRules, targetRules } from "./leg-format";
import { ActionMenu } from "./strategy-menu";
import { Button, Skeleton, Switch } from "./ui";

type LegPanel = "exit" | "partial" | "sl" | "target" | "risk" | "stop-reentry" | "reenter" | "retry" | "flat" | "place-stop";

function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    const extra = Object.entries(error.fields)
      .map(([key, message]) => `${key}: ${message}`)
      .join(" ");
    return extra ? `${error.message} ${extra}` : error.message;
  }
  return "Something went wrong. Try again.";
}

function parseNumber(value: string): number | null {
  if (!value.trim()) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

export function legCan(leg: LegRow) {
  const open = leg.state === "AP" || leg.state === "NP";
  return {
    exit: leg.state !== "DONE",
    partial: open && leg.open_lots > 1,
    sl: open && leg.sl_levels.length > 0,
    target: open && leg.target_levels.length > 0,
    risk: open || leg.state === "WT",
    stopReentry: !leg.reentry_frozen && (Boolean(leg.reentry_on) || leg.state === "WT"),
    reenter: leg.can_reenter ?? leg.state === "DONE",
  };
}

function heldTotal(leg: LegRow): number {
  const total = leg.accounts.reduce((sum, account) => sum + held(account), 0);
  return total > 0 ? total : leg.open_lots;
}

function where(leg: LegRow): string {
  return leg.mode === "live" ? "at market" : "on paper";
}

function splitText(leg: LegRow, lots: (account: LegRow["accounts"][number]) => number): string | null {
  const unit = legUnit(leg);
  const parts = leg.accounts.filter((account) => lots(account) > 0);
  if (parts.length < 2) return null;
  return parts.map((account) => `${lotsText(lots(account), unit)} ${account.label}`).join(" · ");
}

export function exitQuestion(leg: LegRow): string {
  if (leg.state === "WT") return `Cancel the waiting ${leg.display}?`;
  return `Exit ${lotsText(heldTotal(leg), legUnit(leg))} ${leg.display} ${where(leg)}?`;
}

function useAct(onDone: (leg: LegOut) => void, close: () => void) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  async function act(action: () => Promise<LegOut>) {
    setBusy(true);
    setFailure(null);
    try {
      const updated = await action();
      close();
      onDone(updated);
    } catch (error) {
      setFailure(errorText(error));
    } finally {
      setBusy(false);
    }
  }
  return { busy, failure, act };
}

function PopActions({
  label,
  cancelLabel = "Cancel",
  tone,
  busy,
  disabled,
  submit,
  onConfirm,
  onCancel,
}: {
  label: string;
  cancelLabel?: string;
  tone: "primary" | "danger";
  busy: boolean;
  disabled?: boolean;
  submit?: boolean;
  onConfirm?: () => void;
  onCancel: () => void;
}) {
  return (
    <div className="pop-actions">
      <Button size="sm" variant="ghost" onClick={onCancel} disabled={busy} data-autofocus={submit ? undefined : ""}>
        {cancelLabel}
      </Button>
      <Button
        size="sm"
        variant={tone}
        type={submit ? "submit" : "button"}
        busy={busy}
        disabled={disabled}
        onClick={onConfirm}
      >
        {label}
      </Button>
    </div>
  );
}

function Failure({ text }: { text: string | null }) {
  return text ? (
    <p className="pop-error" role="alert">
      {text}
    </p>
  ) : null;
}

function ExitPop({ leg, close, onDone }: { leg: LegRow; close: () => void; onDone: (leg: LegOut) => void }) {
  const { busy, failure, act } = useAct(onDone, close);
  const [remark, setRemark] = useState("");
  const split = splitText(leg, (account) => held(account as LegAccount));
  return (
    <form
      className="pop-form"
      onSubmit={(event) => {
        event.preventDefault();
        void act(() => legsApi.exit(leg.uid, remark.trim() || undefined));
      }}
    >
      <p className="pop-title">{exitQuestion(leg)}</p>
      {split && <p className="pop-meta">{split}</p>}
      <input
        className="pop-input"
        aria-label="Note (optional)"
        placeholder="Note (optional)"
        maxLength={120}
        value={remark}
        onChange={(event) => setRemark(event.target.value)}
      />
      <Failure text={failure} />
      <PopActions
        label={leg.state === "WT" ? "Cancel leg" : "Exit"}
        cancelLabel={leg.state === "WT" ? "Keep waiting" : "Cancel"}
        tone="danger"
        busy={busy}
        submit
        onCancel={close}
      />
    </form>
  );
}

function PartialPop({ leg, close, onDone }: { leg: LegRow; close: () => void; onDone: (leg: LegOut) => void }) {
  const { busy, failure, act } = useAct(onDone, close);
  const [lots, setLots] = useState("1");
  const unit = legUnit(leg);
  const count = /^\d+$/.test(lots.trim()) ? Number(lots) : 0;
  const valid = count >= 1 && count < leg.open_lots;
  const split = valid ? splitText(leg, (account) => count * account.multiplier) : null;
  return (
    <form
      className="pop-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (valid) void act(() => legsApi.partialExit(leg.uid, count));
      }}
    >
      <p className="pop-title">Partial exit · {leg.display}</p>
      <div className="pop-field">
        <label htmlFor={`partial-${leg.uid}`}>{unit === "lots" ? "Lots" : unit === "contracts" ? "Contracts" : "Shares"}</label>
        <input
          id={`partial-${leg.uid}`}
          inputMode="numeric"
          value={lots}
          aria-invalid={!valid || undefined}
          onChange={(event) => setLots(event.target.value)}
        />
        <span className="pop-meta">of {lotsText(leg.open_lots, unit)} open</span>
      </div>
      {split && <p className="pop-meta">{split}</p>}
      <Failure text={failure} />
      <PopActions
        label={valid ? `Exit ${lotsText(count, unit)} ${where(leg)}` : "Exit"}
        tone="danger"
        busy={busy}
        disabled={!valid}
        submit
        onCancel={close}
      />
    </form>
  );
}

function LevelPop({
  leg,
  what,
  close,
  onDone,
}: {
  leg: LegRow;
  what: "sl" | "target";
  close: () => void;
  onDone: (leg: LegOut) => void;
}) {
  const { busy, failure, act } = useAct(onDone, close);
  const levels = what === "sl" ? leg.sl_levels : leg.target_levels;
  const start = what === "sl" && leg.primary_sl !== null && leg.primary_sl < levels.length ? leg.primary_sl : 0;
  const [index, setIndex] = useState(start);
  const [value, setValue] = useState(levels[start] ? String(levels[start].value) : "");
  const number = parseNumber(value);
  const valid = number !== null && number > 0;
  const level = levels[index];
  const name = what === "sl" ? "Stop-loss" : "Target";
  return (
    <form
      className="pop-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (valid) void act(() => legsApi.modify(leg.uid, { what: what === "sl" ? "SL" : "target", value: number, index, force: true }));
      }}
    >
      <p className="pop-title">
        {name} · {leg.display}
      </p>
      {levels.length > 1 && (
        <select
          className="pop-input"
          aria-label={`${name} level`}
          value={index}
          onChange={(event) => {
            const next = Number(event.target.value);
            setIndex(next);
            setValue(String(levels[next]?.value ?? ""));
          }}
        >
          {levels.map((item, position) => (
            <option key={position} value={position}>
              #{position + 1} {item.isSpot ? "underlying " : ""}
              {formatPrice(item.value)}
              {what === "sl" && position === leg.primary_sl ? " · trailing" : ""}
            </option>
          ))}
        </select>
      )}
      <div className="pop-field">
        <label htmlFor={`level-${what}-${leg.uid}`}>{level?.isSpot ? "Underlying" : "Price"}</label>
        <input
          id={`level-${what}-${leg.uid}`}
          inputMode="decimal"
          value={value}
          aria-invalid={!valid || undefined}
          onChange={(event) => setValue(event.target.value)}
        />
      </div>
      <p className="pop-meta">
        Now {formatPrice(level?.value)}
        {leg.mark !== null && !level?.isSpot && <> · LTP {formatPrice(leg.mark)}</>}
        {what === "sl" && leg.trail_on && <> · trails from here</>}
      </p>
      <Failure text={failure} />
      <PopActions label="Save" tone="primary" busy={busy} disabled={!valid} submit onCancel={close} />
    </form>
  );
}

function ConfirmPop({
  title,
  meta,
  label,
  tone = "primary",
  run,
  close,
  onDone,
}: {
  title: string;
  meta?: ReactNode;
  label: string;
  tone?: "primary" | "danger";
  run: () => Promise<LegOut>;
  close: () => void;
  onDone: (leg: LegOut) => void;
}) {
  const { busy, failure, act } = useAct(onDone, close);
  return (
    <div className="pop-form">
      <p className="pop-title">{title}</p>
      {meta && <p className="pop-meta">{meta}</p>}
      <Failure text={failure} />
      <PopActions label={label} tone={tone} busy={busy} onConfirm={() => void act(run)} onCancel={close} />
    </div>
  );
}

function RiskPop({ leg, close, onDone }: { leg: LegRow; close: () => void; onDone: (leg: LegOut) => void }) {
  const [full, setFull] = useState<LegOut | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const { busy, failure, act } = useAct(onDone, close);
  useEffect(() => {
    let active = true;
    legsApi.get(leg.uid).then(
      (data) => active && setFull(data),
      (error: unknown) => active && setProblem(errorText(error)),
    );
    return () => {
      active = false;
    };
  }, [leg.uid]);
  if (problem) return <Failure text={problem} />;
  if (!full) return <Skeleton lines={3} />;
  return (
    <RiskForm
      leg={full}
      busy={busy}
      failure={failure}
      onCancel={close}
      onSubmit={(body) => void act(() => legsApi.risk(leg.uid, body))}
    />
  );
}

export function LegRowActions({
  leg,
  onDone,
  compact,
}: {
  leg: LegRow;
  onDone: (leg: LegOut) => void;
  compact?: boolean;
}) {
  const [panel, setPanel] = useState<LegPanel | null>(null);
  const exitRef = useRef<HTMLButtonElement>(null);
  const slRef = useRef<HTMLButtonElement>(null);
  const targetRef = useRef<HTMLButtonElement>(null);
  const moreRef = useRef<HTMLSpanElement>(null);
  const can = legCan(leg);
  const close = () => setPanel(null);
  const toggle = (next: LegPanel) => setPanel((current) => (current === next ? null : next));
  const anchor: Record<LegPanel, RefObject<HTMLElement | null>> = {
    exit: exitRef,
    sl: slRef,
    target: targetRef,
    partial: moreRef,
    risk: moreRef,
    "stop-reentry": moreRef,
    reenter: moreRef,
    retry: moreRef,
    flat: moreRef,
    "place-stop": moreRef,
  };
  const unit = legUnit(leg);
  const reenterSplit = leg.accounts.map((account) => `${lotsText(leg.lots * account.multiplier, unit)} ${account.label}`).join(" · ");
  const own = leg.accounts.length === 1 ? leg.accounts[0] : null;
  const ownCan = own ? accountCan(leg, own) : null;
  const ownStop = own ? currentStop(leg, own) : null;
  const anyMore =
    can.partial || can.risk || can.stopReentry || can.reenter || Boolean(ownCan && (ownCan.retry || ownCan.flat || ownCan.stop));

  return (
    <span className="leg-acts" data-compact={compact || undefined} onClick={(event) => event.stopPropagation()}>
      <IconAction
        ref={slRef}
        label={can.sl ? "Modify stop-loss" : "No stop-loss to modify"}
        disabled={!can.sl}
        pressed={panel === "sl"}
        onClick={() => toggle("sl")}
      >
        <StopLossIcon size={15} />
      </IconAction>
      <IconAction
        ref={targetRef}
        label={can.target ? "Modify target" : "No target to modify"}
        disabled={!can.target}
        pressed={panel === "target"}
        onClick={() => toggle("target")}
      >
        <TargetIcon size={15} />
      </IconAction>
      <IconAction
        ref={exitRef}
        label={leg.state === "WT" ? "Cancel the waiting leg" : can.exit ? "Exit the leg" : "Closed"}
        tone="danger"
        disabled={!can.exit}
        pressed={panel === "exit"}
        onClick={() => toggle("exit")}
      >
        <ExitIcon size={15} />
      </IconAction>
      <span ref={moreRef} className="leg-acts-more">
        <ActionMenu
          label="More leg actions"
          disabled={!anyMore}
          icon={<MoreIcon size={15} />}
          items={[
            { label: "Partial exit…", onSelect: () => setPanel("partial"), disabled: !can.partial },
            { label: "Edit stop, target and trailing…", onSelect: () => setPanel("risk"), disabled: !can.risk },
            {
              label: leg.reentry_frozen ? "Re-entry stopped" : "Stop re-entry…",
              onSelect: () => setPanel("stop-reentry"),
              disabled: !can.stopReentry,
            },
            { label: "Re-enter now…", onSelect: () => setPanel("reenter"), disabled: !can.reenter },
            { label: "Retry entry…", onSelect: () => setPanel("retry"), disabled: !ownCan?.retry, hidden: !own },
            { label: "Mark as closed…", onSelect: () => setPanel("flat"), disabled: !ownCan?.flat, hidden: !own },
            { label: "Place stop order…", onSelect: () => setPanel("place-stop"), disabled: !ownCan?.stop, hidden: !own },
          ]}
        />
      </span>
      {panel && (
        <Popover
          anchor={anchor[panel]}
          onClose={close}
          label={panel}
          wide={panel === "risk"}
        >
          {panel === "exit" && <ExitPop leg={leg} close={close} onDone={onDone} />}
          {panel === "partial" && <PartialPop leg={leg} close={close} onDone={onDone} />}
          {(panel === "sl" || panel === "target") && <LevelPop key={panel} leg={leg} what={panel} close={close} onDone={onDone} />}
          {panel === "risk" && <RiskPop leg={leg} close={close} onDone={onDone} />}
          {panel === "stop-reentry" && (
            <ConfirmPop
              title={`Stop re-entry for ${leg.display}?`}
              meta={leg.state === "WT" ? "Also cancels this waiting leg. Open lots keep their stop and target." : "Open lots keep their stop and target."}
              label="Stop re-entry"
              run={() => legsApi.stopReentry(leg.uid)}
              close={close}
              onDone={onDone}
            />
          )}
          {panel === "reenter" && (
            <ConfirmPop
              title={`${leg.side === "buy" ? "Buy" : "Sell"} ${lotsText(leg.lots, unit)} ${leg.display} again ${where(leg)}?`}
              meta={`${leg.accounts.length > 1 ? `${reenterSplit} · ` : ""}same rules · cycle ${leg.cycle + 1}`}
              label="Re-enter"
              run={() => legsApi.reenter(leg.uid)}
              close={close}
              onDone={onDone}
            />
          )}
          {own && panel === "retry" && (
            <ConfirmPop
              title={`Send the missing ${lotsText(Math.max(0, own.lots - own.entered), unit)} in ${own.label} ${where(leg)}?`}
              label="Retry entry"
              run={() => legsApi.account(leg.uid, own.account_id, "retry")}
              close={close}
              onDone={onDone}
            />
          )}
          {own && panel === "flat" && <FlatPop leg={leg} account={own} close={close} onDone={onDone} />}
          {own && panel === "place-stop" && (
            <ConfirmPop
              title={`Place a stop order for ${lotsText(held(own), unit)} in ${own.label}${ownStop !== null ? ` at ${formatPrice(ownStop)}` : ""}?`}
              meta="Clears earlier refusals. The stop stays watched here too."
              label="Place stop"
              run={() => legsApi.account(leg.uid, own.account_id, "stop")}
              close={close}
              onDone={onDone}
            />
          )}
        </Popover>
      )}
    </span>
  );
}

export function IconAction({
  ref,
  label,
  tone,
  disabled,
  pressed,
  onClick,
  children,
}: {
  ref?: RefObject<HTMLButtonElement | null>;
  label: string;
  tone?: "danger";
  disabled?: boolean;
  pressed?: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      ref={ref}
      type="button"
      className="icon-act"
      data-tone={tone}
      aria-label={label}
      title={label}
      aria-expanded={pressed}
      disabled={disabled}
      onClick={(event) => {
        event.stopPropagation();
        onClick();
      }}
    >
      {children}
    </button>
  );
}

type RuleDraft = { on: string; value: string };

function RuleList({
  id,
  label,
  rules,
  onChange,
  currency = "INR",
}: {
  id: string;
  label: string;
  rules: RuleDraft[];
  onChange: (rules: RuleDraft[]) => void;
  currency?: "INR" | "USD";
}) {
  return (
    <div className="rule-list">
      {rules.map((rule, position) => (
        <div key={position} className="rule-row">
          <select
            id={`${id}-${position}-on`}
            aria-label={`${label} ${position + 1} type`}
            value={rule.on}
            onChange={(event) => onChange(rules.map((item, at) => (at === position ? { ...item, on: event.target.value } : item)))}
          >
            {ruleTypes(currency).map((type) => (
              <option key={type.value} value={type.value}>
                {type.label}
              </option>
            ))}
          </select>
          <input
            id={`${id}-${position}-value`}
            aria-label={`${label} ${position + 1} value`}
            inputMode="decimal"
            value={rule.value}
            aria-invalid={parseNumber(rule.value) === null || undefined}
            onChange={(event) => onChange(rules.map((item, at) => (at === position ? { ...item, value: event.target.value } : item)))}
          />
          {rules.length > 1 && (
            <button
              type="button"
              className="icon-act"
              aria-label={`Remove ${label.toLowerCase()} ${position + 1}`}
              title="Remove"
              onClick={() => onChange(rules.filter((_, at) => at !== position))}
            >
              ×
            </button>
          )}
        </div>
      ))}
      <button type="button" className="link-button" onClick={() => onChange([...rules, { on: "%", value: "" }])}>
        + {label}
      </button>
    </div>
  );
}

function RiskForm({
  leg,
  busy,
  failure,
  onCancel,
  onSubmit,
}: {
  leg: LegOut;
  busy: boolean;
  failure: string | null;
  onCancel: () => void;
  onSubmit: (body: LegRisk) => void;
}) {
  const id = `risk-${leg.uid}`;
  const initialSl = slRules(leg.sl).map((rule) => ({ on: rule.SLon, value: String(rule.SLvalue) }));
  const initialTarget = targetRules(leg.target).map((rule) => ({ on: rule.targetOn, value: String(rule.targetValue) }));
  const [slOn, setSlOn] = useState(initialSl.length > 0);
  const [sl, setSl] = useState<RuleDraft[]>(initialSl.length ? initialSl : [{ on: "%", value: "" }]);
  const [targetOn, setTargetOn] = useState(initialTarget.length > 0);
  const [target, setTarget] = useState<RuleDraft[]>(initialTarget.length ? initialTarget : [{ on: "%", value: "" }]);
  const [trailOn, setTrailOn] = useState(Boolean(leg.trail?.isTrailSL));
  const [trailType, setTrailType] = useState<"val" | "%">(leg.trail?.trailSLon === "%" ? "%" : "val");
  const [trailX, setTrailX] = useState(String(leg.trail?.trailSL_X ?? ""));
  const [trailY, setTrailY] = useState(String(leg.trail?.trailSL_Y ?? ""));
  const [problem, setProblem] = useState<string | null>(null);
  const currency = legCurrency(leg);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const bad = (rules: RuleDraft[]) => rules.some((rule) => parseNumber(rule.value) === null);
    if (slOn && bad(sl)) return setProblem("Enter a number for every stop-loss rule.");
    if (targetOn && bad(target)) return setProblem("Enter a number for every target rule.");
    const x = parseNumber(trailX);
    const y = parseNumber(trailY);
    if (trailOn && (x === null || y === null || x <= 0 || y <= 0)) return setProblem("Enter both trailing steps, above 0.");
    if (trailOn && !slOn) return setProblem("Trailing moves the stop-loss: turn the stop-loss on too.");
    setProblem(null);
    onSubmit({
      sl: slOn ? { isSL: true, SLs: sl.map((rule) => ({ SLon: rule.on, SLvalue: Number(rule.value) })) } : { isSL: false },
      target: targetOn
        ? { isTarget: true, targets: target.map((rule) => ({ targetOn: rule.on, targetValue: Number(rule.value) })) }
        : { isTarget: false },
      trail: trailOn ? { isTrailSL: true, trailSLon: trailType, trailSL_X: x ?? 0, trailSL_Y: y ?? 0 } : { isTrailSL: false },
    });
  }

  return (
    <form className="pop-form risk-form" onSubmit={submit} noValidate>
      <p className="pop-title">Rules · {leg.display}</p>
      <p className="pop-meta">
        From entry {formatPrice(leg.entry_price)}
        {leg.entry_spot !== null && <> · underlying {formatPrice(leg.entry_spot)}</>}. Replaces the current rules.
      </p>
      <Switch id={`${id}-sl`} checked={slOn} onChange={setSlOn} label="Stop-loss" />
      {slOn && <RuleList id={`${id}-sl-rules`} label="Stop" rules={sl} onChange={setSl} currency={currency} />}
      <Switch id={`${id}-target`} checked={targetOn} onChange={setTargetOn} label="Target" />
      {targetOn && <RuleList id={`${id}-target-rules`} label="Target" rules={target} onChange={setTarget} currency={currency} />}
      <Switch id={`${id}-trail`} checked={trailOn} onChange={setTrailOn} label="Trailing stop" />
      {trailOn && (
        <div className="rule-row">
          <select aria-label="Trailing steps in" value={trailType} onChange={(event) => setTrailType(event.target.value as "val" | "%")}>
            <option value="val">Points</option>
            <option value="%">Percent</option>
          </select>
          <input aria-label="Every (X)" placeholder="Every X" inputMode="decimal" value={trailX} onChange={(event) => setTrailX(event.target.value)} />
          <input aria-label="Move stop (Y)" placeholder="Move Y" inputMode="decimal" value={trailY} onChange={(event) => setTrailY(event.target.value)} />
        </div>
      )}
      <Failure text={problem ?? failure} />
      <PopActions label="Save rules" tone="primary" busy={busy} submit onCancel={onCancel} />
    </form>
  );
}

type AccountAction = "exit" | "retry" | "flat" | "stop";

type ActionLeg = LegRow & Partial<Pick<LegOut, "execution">>;
type ActionAccount = LegRowAccount & Partial<Pick<LegAccount, "levels">>;

function currentStop(leg: ActionLeg, account: ActionAccount): number | null {
  const own = leg.execution?.levels_from === "fill" ? account.levels : null;
  const levels = own ? own.sl_levels : leg.sl_levels;
  const primary = own ? own.primary_sl : leg.primary_sl;
  return primary !== null ? (levels[primary]?.value ?? null) : null;
}

export function accountCan(leg: ActionLeg, account: ActionAccount) {
  const open = leg.state === "AP" || leg.state === "NP";
  const holding = held(account);
  return {
    exit: holding > 0 && account.status !== "exiting",
    retry:
      open &&
      leg.strategy_state === "running" &&
      account.status !== "entering" &&
      (account.status === "failed" || account.entered < account.lots),
    flat: holding > 0 || account.status === "exit_failed",
    stop:
      open &&
      leg.mode === "live" &&
      Boolean(leg.execution?.sl_order?.enabled) &&
      holding > 0 &&
      (account.stop_state === "watching" || account.stop_state === "none"),
  };
}

function FlatPop({
  leg,
  account,
  close,
  onDone,
}: {
  leg: ActionLeg;
  account: ActionAccount;
  close: () => void;
  onDone: (leg: LegOut) => void;
}) {
  const { busy, failure, act } = useAct(onDone, close);
  const [price, setPrice] = useState("");
  const number = parseNumber(price);
  const valid = !price.trim() || (number !== null && number > 0);
  return (
    <form
      className="pop-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (valid) void act(() => legsApi.account(leg.uid, account.account_id, "flat", number !== null ? { price: number } : {}));
      }}
    >
      <p className="pop-title">Mark {account.label} closed? No order is sent.</p>
      <p className="pop-meta">For {lotsText(held(account), legUnit(leg))} you already closed at the broker.</p>
      <div className="pop-field">
        <label htmlFor={`flat-${leg.uid}-${account.account_id}`}>Exit price</label>
        <input
          id={`flat-${leg.uid}-${account.account_id}`}
          inputMode="decimal"
          placeholder="optional"
          value={price}
          aria-invalid={!valid || undefined}
          onChange={(event) => setPrice(event.target.value)}
        />
      </div>
      <Failure text={failure} />
      <PopActions label="Mark closed" tone="primary" busy={busy} disabled={!valid} submit onCancel={close} />
    </form>
  );
}

export function AccountActions({
  leg,
  account,
  onDone,
}: {
  leg: ActionLeg;
  account: ActionAccount;
  onDone: (leg: LegOut) => void;
}) {
  const [panel, setPanel] = useState<AccountAction | null>(null);
  const exitRef = useRef<HTMLButtonElement>(null);
  const moreRef = useRef<HTMLSpanElement>(null);
  const can = accountCan(leg, account);
  const unit = legUnit(leg);
  const close = () => setPanel(null);
  const missing = Math.max(0, account.lots - account.entered);
  const stop = currentStop(leg, account);
  const run = (action: AccountAction) => () => legsApi.account(leg.uid, account.account_id, action);
  return (
    <span className="leg-acts" onClick={(event) => event.stopPropagation()}>
      <IconAction
        ref={exitRef}
        label={`Exit ${account.label} only`}
        tone="danger"
        disabled={!can.exit}
        pressed={panel === "exit"}
        onClick={() => setPanel(panel === "exit" ? null : "exit")}
      >
        <ExitIcon size={15} />
      </IconAction>
      <span ref={moreRef} className="leg-acts-more">
        <ActionMenu
          label={`More for ${account.label}`}
          icon={<MoreIcon size={15} />}
          disabled={!can.retry && !can.flat && !can.stop}
          items={[
            { label: "Retry entry…", onSelect: () => setPanel("retry"), disabled: !can.retry },
            { label: "Mark as closed…", onSelect: () => setPanel("flat"), disabled: !can.flat },
            { label: "Place stop order…", onSelect: () => setPanel("stop"), disabled: !can.stop },
          ]}
        />
      </span>
      {panel && (
        <Popover anchor={panel === "exit" ? exitRef : moreRef} onClose={close} label={panel}>
          {panel === "exit" && (
            <ConfirmPop
              title={`Exit ${lotsText(held(account), unit)} ${leg.display} in ${account.label} ${where(leg)}?`}
              meta={account.status === "exit_failed" ? "Retries the failed exit. Other accounts stay." : "Other accounts stay."}
              label="Exit"
              tone="danger"
              run={run("exit")}
              close={close}
              onDone={onDone}
            />
          )}
          {panel === "retry" && (
            <ConfirmPop
              title={`Send the missing ${lotsText(missing, unit)} in ${account.label} ${where(leg)}?`}
              label="Retry entry"
              run={run("retry")}
              close={close}
              onDone={onDone}
            />
          )}
          {panel === "flat" && <FlatPop leg={leg} account={account} close={close} onDone={onDone} />}
          {panel === "stop" && (
            <ConfirmPop
              title={`Place a stop order for ${lotsText(held(account), unit)} in ${account.label}${stop !== null ? ` at ${formatPrice(stop)}` : ""}?`}
              meta="Clears earlier refusals. The stop stays watched here too."
              label="Place stop"
              run={run("stop")}
              close={close}
              onDone={onDone}
            />
          )}
        </Popover>
      )}
    </span>
  );
}
