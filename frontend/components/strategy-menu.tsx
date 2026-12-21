"use client";

import Link from "next/link";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import { Floating } from "./floating";

export type MenuItem =
  | { label: string; onSelect: () => void; danger?: boolean; disabled?: boolean; hidden?: boolean }
  | { label: string; href: string; hidden?: boolean };

export function ActionMenu({
  label,
  items,
  disabled,
  icon,
}: {
  label: string;
  items: MenuItem[];
  disabled?: boolean;
  icon?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const id = useId();
  const visible = items.filter((item) => !item.hidden);

  useEffect(() => {
    if (!open) return;
    function onPointer(event: PointerEvent) {
      const target = event.target as Node;
      if (!root.current?.contains(target) && !list.current?.contains(target)) setOpen(false);
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  function toggle() {
    setOpen((value) => !value);
  }

  return (
    <div className="strat-menu" ref={root}>
      <button
        type="button"
        className="strat-menu-button"
        ref={button}
        aria-label={label}
        title={label}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        disabled={disabled || visible.length === 0}
        onClick={toggle}
      >
        {icon ?? (
          <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
            <circle cx="3.5" cy="8" r="1.3" fill="currentColor" />
            <circle cx="8" cy="8" r="1.3" fill="currentColor" />
            <circle cx="12.5" cy="8" r="1.3" fill="currentColor" />
          </svg>
        )}
      </button>
      {open && (
        <Floating anchor={button} panel={list} placement="below-end">
          {(style) => (
            <div className="strat-menu-list" role="menu" id={id} ref={list} style={style}>
              {visible.map((item) =>
                "href" in item ? (
                  <Link key={item.label} role="menuitem" className="strat-menu-item" href={item.href}>
                    {item.label}
                  </Link>
                ) : (
                  <button
                    key={item.label}
                    type="button"
                    role="menuitem"
                    className="strat-menu-item"
                    data-danger={item.danger || undefined}
                    disabled={item.disabled}
                    onClick={() => {
                      setOpen(false);
                      item.onSelect();
                    }}
                  >
                    {item.label}
                  </button>
                ),
              )}
            </div>
          )}
        </Floating>
      )}
    </div>
  );
}
