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
