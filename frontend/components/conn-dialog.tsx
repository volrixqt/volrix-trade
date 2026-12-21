"use client";

import { useEffect, useRef, type MouseEvent, type ReactNode } from "react";

export function ConnDialog({
  label,
  onClose,
  size = "md",
  children,
}: {
  label: string;
  onClose: () => void;
  size?: "sm" | "md" | "lg" | "xl";
  children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const pressed = useRef<EventTarget | null>(null);

  useEffect(() => {
    const node = dialog.current;
    if (node && !node.open) node.showModal();
    return () => node?.close();
  }, []);

  function onBackdrop(event: MouseEvent<HTMLDialogElement>) {
    if (event.target === dialog.current && pressed.current === dialog.current) onClose();
  }

  return (
    <dialog
      ref={dialog}
      className="conn-dialog"
      data-size={size}
      aria-label={label}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onMouseDown={(event) => {
        pressed.current = event.target;
      }}
      onClick={onBackdrop}
    >
      <button type="button" className="conn-dialog-close" onClick={onClose} aria-label="Close">
        <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
          <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
        </svg>
      </button>
      <div className="conn-dialog-body">{children}</div>
    </dialog>
  );
}
