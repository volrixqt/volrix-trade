"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";

import {
  ApiError,
  api,
  toApiError,
  type ApiTokenScope,
  type OAuthRequest,
  type TwoFactorStatus,
} from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { AuthCard } from "./auth-card";
import { FormAlert } from "./form-alert";
import { CodeField } from "./settings-security";
import { TextField } from "./text-field";

const FIELDS = [
  "client_id",
  "redirect_uri",
  "response_type",
  "state",
  "code_challenge",
  "code_challenge_method",
  "scope",
] as const;

const CHOICES: { value: ApiTokenScope; label: string; hint: string }[] = [
  { value: "read", label: "Read only", hint: "Looks at everything you can see. Can't place orders or change anything." },
  {
    value: "full",
    label: "Full access (can place orders)",
    hint: "Does everything you can here, including live orders, starting strategies and the kill switch.",
  },
];

type Errors = Partial<Record<"password" | "code", string>>;

function leave(url: string) {
  try {
    const target = new URL(url);
    if (target.protocol === "https:" || target.protocol === "http:") window.location.assign(target.toString());
  } catch {}
}

export function OAuthAuthorize() {
  const searchParams = useSearchParams();
  const asked = Object.fromEntries(FIELDS.map((name) => [name, searchParams.get(name) ?? ""])) as Record<
    (typeof FIELDS)[number],
    string
  >;
  const request = useApi<OAuthRequest>(`/oauth/authorize?${new URLSearchParams(asked).toString()}`);
  const twoFactor = useApi<TwoFactorStatus>("/auth/2fa");
  const needsCode = twoFactor.data?.enabled ?? false;
  const [access, setAccess] = useState<ApiTokenScope>("read");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [errors, setErrors] = useState<Errors>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function allow(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    const found: Errors = {};
    if (!password) found.password = "Enter your password.";
    if (needsCode && !code.trim()) found.code = "Enter a code from your app or a recovery code.";
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    setBusy(true);
    try {
      const body = { ...asked, access, password, code: needsCode ? code : null };
      const { redirect } = await api<{ redirect: string }>("/oauth/authorize", { body });
      setPassword("");
      leave(redirect);
    } catch (reason) {
      if (reason instanceof ApiError && Object.keys(reason.fields).length > 0) setErrors(reason.fields);
      else setFailure(toApiError(reason, "Couldn't approve the assistant.").message);
      setCode("");
      setBusy(false);
    }
  }

  if (request.error) {
    return (
      <AuthCard title="This assistant can't connect" description={<p>{request.error.message}</p>}>
        <div className="auth-callback-actions">
          <Link href="/mcp" className="button button-secondary">
            API &amp; MCP
          </Link>
        </div>
      </AuthCard>
    );
  }

  if (!request.data) {
    return (
      <AuthCard
        title="Connect an assistant"
        description={
          <p className="auth-callback-progress" aria-live="polite">
            <span className="spinner" aria-hidden="true" />
            Checking the request…
          </p>
        }
      >
        {null}
      </AuthCard>
    );
  }

  const { client_name: name, redirect_host: host, requested_scope: requested, deny, problem } = request.data;

  if (problem) {
    return (
      <AuthCard title={`${name} can't connect`} description={<p>{problem}</p>}>
        <div className="auth-callback-actions">
          <button type="button" className="button button-secondary" onClick={() => leave(deny)}>
            Back to {host}
          </button>
        </div>
      </AuthCard>
    );
  }

  return (
    <AuthCard
      eyebrow="MCP sign-in"
      title={`Connect ${name}?`}
      description={
        <p>
          <strong>{name}</strong> wants to use this Volrix Trade workspace. If you allow it, you go back to{" "}
          <strong>{host}</strong> and the assistant gets its own API token, listed as “{name} (OAuth)” on the API
          &amp; MCP page, where you can revoke it.
        </p>
      }
    >
      <form className="form auth-entry-form oauth-consent" onSubmit={allow} noValidate>
        {failure && <FormAlert>{failure}</FormAlert>}
        <fieldset className="token-scope">
          <legend>What it may do</legend>
          {CHOICES.map((choice) => (
            <label key={choice.value} className="token-scope-choice">
              <input
                type="radio"
                name="oauth-access"
                value={choice.value}
                checked={access === choice.value}
                onChange={() => setAccess(choice.value)}
              />
              <span>
                {choice.label}
                <small>{choice.hint}</small>
              </span>
            </label>
          ))}
        </fieldset>
        {requested === "full" && access === "read" && (
          <p className="field-hint">The assistant asked for full access. Read only is enough to look and report.</p>
        )}
        <TextField
          id="oauth-password"
          label="Your password"
          type="password"
          autoComplete="current-password"
          autoFocus
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          error={errors.password}
        />
        {needsCode && (
          <CodeField id="oauth-code" value={code} onChange={setCode} error={errors.code} allowRecovery />
        )}
        <div className="oauth-consent-actions">
          <button type="button" className="button button-ghost" onClick={() => leave(deny)} disabled={busy}>
            Deny
          </button>
          <button type="submit" className="button button-primary" disabled={busy}>
            {busy ? "Allowing…" : "Allow"}
          </button>
        </div>
      </form>
    </AuthCard>
  );
}
