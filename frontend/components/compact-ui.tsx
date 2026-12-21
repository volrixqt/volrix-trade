"use client";

import { useEffect, useId, useRef, useState, type ReactNode, type RefObject } from "react";

import { formatClockSeconds } from "@/lib/format";
import { useMonitor } from "@/lib/monitor";

import { Floating, type Placement } from "./floating";
import { InfoIcon } from "./icons";

export function Popover({
  anchor,
  onClose,
  label,
  placement = "below-end",
  wide,
  children,
}: {
  anchor: RefObject<HTMLElement | null>;
  onClose: () => void;
  label: string;
  placement?: Placement;
  wide?: boolean;
  children: ReactNode;
}) {
  const panel = useRef<HTMLDivElement>(null);
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  });

  useEffect(() => {
    function onPointer(event: PointerEvent) {
      const target = event.target as Node;
      if (panel.current?.contains(target) || anchor.current?.contains(target)) return;
      if ((target as Element).closest?.(".pop, .strat-menu-list")) return;
      close.current();
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        close.current();
        anchor.current?.focus();
      }
    }
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    const first =
      panel.current?.querySelector<HTMLElement>("[data-autofocus]") ??
      panel.current?.querySelector<HTMLElement>("input, select, textarea");
    first?.focus({ preventScroll: true });
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [anchor]);

  return (
    <Floating anchor={anchor} panel={panel} placement={placement}>
      {(style) => (
        <div
          ref={panel}
          className="pop"
          data-wide={wide || undefined}
          role="dialog"
          aria-label={label}
          style={style}
        >
          {children}
        </div>
      )}
    </Floating>
  );
}

export function InfoTip({ children, label = "More about this" }: { children: ReactNode; label?: string }) {
  const [open, setOpen] = useState<"hover" | "pinned" | null>(null);
  const button = useRef<HTMLSpanElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const id = useId();
  const toggle = () => setOpen((value) => (value === "pinned" ? null : "pinned"));

  useEffect(() => {
    if (open !== "pinned") return;
    function onPointer(event: PointerEvent) {
      const target = event.target as Node;
      if (!panel.current?.contains(target) && !button.current?.contains(target)) setOpen(null);
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(null);
    }
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <>
      <span
        ref={button}
        role="button"
        tabIndex={0}
        className="info-tip"
        aria-label={label}
        aria-expanded={open !== null}
        aria-describedby={open ? id : undefined}
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          toggle();
        }}
        onKeyDown={(event) => {
          if (event.key !== "Enter" && event.key !== " ") return;
          event.preventDefault();
          toggle();
        }}
        onMouseEnter={() => setOpen((value) => value ?? "hover")}
        onMouseLeave={() => setOpen((value) => (value === "hover" ? null : value))}
        onFocus={() => setOpen((value) => value ?? "hover")}
        onBlur={() => setOpen((value) => (value === "hover" ? null : value))}
      >
        <InfoIcon size={13} />
      </span>
      {open && (
        <Floating anchor={button} panel={panel} placement="below-start">
          {(style) => (
            <div ref={panel} id={id} role="tooltip" className="info-tip-panel" style={style}>
              {children}
            </div>
          )}
        </Floating>
      )}
    </>
  );
}

export type SegmentOption<T extends string> = { value: T; label: ReactNode; hint?: string; disabled?: boolean };

export function Segmented<T extends string>({
  id,
  label,
  value,
  options,
  onChange,
  invalid,
}: {
  id?: string;
  label: string;
  value: T;
  options: SegmentOption<T>[];
  onChange: (value: T) => void;
  invalid?: boolean;
}) {
  return (
    <div className="seg" role="radiogroup" aria-label={label} id={id} aria-invalid={invalid || undefined}>
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          role="radio"
          aria-checked={value === option.value}
          title={option.hint}
          disabled={option.disabled}
          onClick={() => {
            if (value !== option.value) onChange(option.value);
          }}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

export function SettingRow({
  label,
  htmlFor,
  tip,
  error,
  children,
  wide,
}: {
  label: string;
  htmlFor?: string;
  tip?: ReactNode;
  error?: string;
  children: ReactNode;
  wide?: boolean;
}) {
  return (
    <div className="set-row" data-wide={wide || undefined} data-invalid={error ? true : undefined}>
      <div className="set-label">
        {htmlFor ? <label htmlFor={htmlFor}>{label}</label> : <span>{label}</span>}
        {tip && <InfoTip label={`About ${label.toLowerCase()}`}>{tip}</InfoTip>}
      </div>
      <div className="set-control">
        {children}
        {error && <p className="field-error">{error}</p>}
      </div>
    </div>
  );
}

export function LiveBadge() {
  const { data, streaming, error } = useMonitor();
  const state = streaming ? "live" : data ? "polling" : error ? "offline" : "connecting";
  const text = { live: "Live", polling: "Polling", offline: "Offline", connecting: "Connecting" }[state];
  const title = {
    live: "Statuses, legs and P&L arrive on the live push stream",
    polling: "The push stream is down; refreshing every 2 s",
    offline: error ?? "Can't reach the server",
    connecting: "Connecting to the live stream",
  }[state];
  return (
    <span className="live-badge" data-state={state} title={title} aria-live="polite">
      <span className="live-dot" aria-hidden="true" />
      {text}
      {data?.at && <span className="live-asof">as of {formatClockSeconds(data.at)}</span>}
    </span>
  );
}
