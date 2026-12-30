"use client";

import { useState, type InputHTMLAttributes } from "react";

import { InfoTip } from "./compact-ui";
import { EyeIcon } from "./icons";

type Props = Omit<InputHTMLAttributes<HTMLInputElement>, "id"> & {
  id: string;
  label: string;
  hint?: string;
  /** Help shown only when asked for, next to the label. */
  tip?: string;
  error?: string;
};

type EyeButtonProps = {
  id: string;
  label: string;
  shown: boolean;
  saved?: boolean;
  disabled?: boolean;
  busy?: boolean;
  onToggle: () => void;
};

export function EyeButton({ id, label, shown, saved, disabled, busy, onToggle }: EyeButtonProps) {
  const action = shown ? "Hide" : saved ? "Show saved" : "Show";
  const title = `${action} ${label}`;
  return (
    <button
      type="button"
      className="eye-button"
      onMouseDown={(event) => event.preventDefault()}
      onClick={onToggle}
      disabled={disabled}
      aria-busy={busy || undefined}
      aria-controls={id}
      aria-label={title}
      data-shown={shown || undefined}
      title={title}
    >
      <EyeIcon open={shown} />
    </button>
  );
}

export function FieldLabel({ htmlFor, label, tip }: { htmlFor: string; label: string; tip?: string }) {
  if (!tip) return <label htmlFor={htmlFor}>{label}</label>;
  return (
    <span className="field-label">
      <label htmlFor={htmlFor}>{label}</label>
      <InfoTip label={`About ${label}`}>{tip}</InfoTip>
    </span>
  );
}

export function TextField({ id, label, hint, tip, error, ...input }: Props) {
  const [shown, setShown] = useState(false);
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [errorId, hintId].filter(Boolean).join(" ") || undefined;
  const field = (
    <input
      id={id}
      name={id}
      aria-invalid={error ? true : undefined}
      aria-describedby={describedBy}
      spellCheck={input.type === "password" ? false : undefined}
      autoCapitalize={input.type === "password" ? "none" : undefined}
      {...input}
      type={input.type === "password" && shown ? "text" : input.type}
    />
  );
  return (
    <div className="field">
      <FieldLabel htmlFor={id} label={label} tip={tip} />
      {input.type === "password" ? (
        <div className="eye-input">
          {field}
          <EyeButton
            id={id}
            label={label}
            shown={shown}
            disabled={input.disabled}
            onToggle={() => setShown((current) => !current)}
          />
        </div>
      ) : (
        field
      )}
      {error && (
        <p id={errorId} className="field-error">
          {error}
        </p>
      )}
      {hint && !error && (
        <p id={hintId} className="field-hint">
          {hint}
        </p>
      )}
    </div>
  );
}
