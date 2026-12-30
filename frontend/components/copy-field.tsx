"use client";

import { useState } from "react";

import { copyText } from "@/lib/clipboard";

export function CopyField({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    const copied = await copyText(value);
    setCopied(copied);
    if (copied) window.setTimeout(() => setCopied(false), 1600);
  }

  return (
    <div className="copy-field">
      <code aria-label={label}>{value}</code>
      <button type="button" className="button button-ghost button-sm" onClick={copy}>
        {copied ? "Copied" : "Copy"}
      </button>
    </div>
  );
}

export function CopyBlock({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    const done = await copyText(value);
    setCopied(done);
    if (done) window.setTimeout(() => setCopied(false), 1600);
  }

  return (
    <div className="copy-block">
      <pre aria-label={label}>{value}</pre>
      <button type="button" className="button button-ghost button-sm" onClick={copy}>
        {copied ? "Copied" : "Copy"}
      </button>
    </div>
  );
}

export function CopyIcon({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    const copied = await copyText(value);
    setCopied(copied);
    if (copied) window.setTimeout(() => setCopied(false), 1600);
  }

  return (
    <button
      type="button"
      className="copy-icon"
      onClick={copy}
      aria-label={copied ? "Copied" : label}
      title={copied ? "Copied" : label}
      data-copied={copied || undefined}
    >
      <svg
        viewBox="0 0 24 24"
        width="14"
        height="14"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
      >
        {copied ? (
          <path d="M20 6 9 17l-5-5" />
        ) : (
          <>
            <rect x="9" y="9" width="12" height="12" rx="2" />
            <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
          </>
        )}
      </svg>
    </button>
  );
}
