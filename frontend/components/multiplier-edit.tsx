"use client";

import { useEffect, useRef, useState } from "react";

import { api, toApiError } from "@/lib/api";
import { useMonitor } from "@/lib/monitor";

import { Floating } from "./floating";
import { Stepper } from "./strategy-accounts";
import { sizing } from "./strategy-status";
import { Button } from "./ui";

export function MultiplierEdit({
  strategyId,
  accountId,
  label,
  value,
  running,
  openLots = 0,
  className,
  onSaved,
}: {
  strategyId: number | string;
  accountId: number;
  label: string;
  value: number;
  running: boolean;
  openLots?: number;
  className?: string;
  onSaved?: () => void;
}) {
  const monitor = useMonitor();
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(value);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [shown, setShown] = useState(value);
  const button = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const current = busy ? shown : value;

  useEffect(() => {
    if (!open) return;
    function onPointer(event: PointerEvent) {
      const target = event.target as Node;
      if (!button.current?.contains(target) && !panel.current?.contains(target)) setOpen(false);
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setOpen(false);
        button.current?.focus();
      }
    }
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  async function save() {
    if (draft === value) {
      setOpen(false);
      return;
    }
    setBusy(true);
    setShown(draft);
    setError(null);
    try {
      await api(`/strategies/${strategyId}/accounts/${accountId}`, { method: "PATCH", body: { multiplier: draft } });
      setOpen(false);
      monitor.refresh();
      onSaved?.();
    } catch (failure) {
      setError(toApiError(failure).message);
    } finally {
      setBusy(false);
    }
  }

  const when = running ? "from the next entry" : "from the next start";
  return (
    <>
      <button
        type="button"
        ref={button}
        className={["mult-edit", className ?? ""].join(" ")}
        aria-haspopup="dialog"
        aria-expanded={open}
        title={`${label}: ${current} lot${current === 1 ? "" : "s"} per strategy lot. Click to change.`}
        onClick={(event) => {
          event.stopPropagation();
          setDraft(value);
          setError(null);
          setOpen((was) => !was);
        }}
      >
        {sizing(current)}
        <svg viewBox="0 0 16 16" width="11" height="11" aria-hidden="true">
          <path d="M10.5 2.5l3 3-7.5 7.5H3v-3z" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
        </svg>
      </button>
      {open && (
        <Floating anchor={button} panel={panel} placement="below-start">
          {(style) => (
            <div
              className="mult-panel"
              role="dialog"
              aria-label={`Lots per strategy lot on ${label}`}
              ref={panel}
              style={style}
              onClick={(event) => event.stopPropagation()}
              onKeyDown={(event) => {
                if (event.key === "Enter") void save();
              }}
            >
              <p className="mult-panel-title">Lots per strategy lot on {label}</p>
              <Stepper label={`${label} lots per strategy lot`} value={draft} disabled={busy} onChange={setDraft} />
              <p className="mult-panel-note" aria-live="polite">
                {draft === value ? (
                  <>Now {sizing(value)}.</>
                ) : (
                  <>
                    <strong>
                      {sizing(value)} → {sizing(draft)}
                    </strong>{" "}
                    {when}
                    {openLots > 0 ? `; the ${openLots} lot${openLots === 1 ? "" : "s"} open now keep their size` : ""}.
                  </>
                )}
              </p>
              {error && <p className="field-error">{error}</p>}
              <div className="mult-panel-buttons">
                <Button size="sm" variant="ghost" disabled={busy} onClick={() => setOpen(false)}>
                  Cancel
                </Button>
                <Button size="sm" variant="primary" busy={busy} disabled={draft === value} onClick={() => void save()}>
                  Save
                </Button>
              </div>
            </div>
          )}
        </Floating>
      )}
    </>
  );
}
