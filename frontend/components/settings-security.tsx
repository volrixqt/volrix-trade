"use client";

import { useMemo, useState, type FormEvent } from "react";
import { encode } from "uqr";

import {
  ApiError,
  api,
  toApiError,
  type SignInSession,
  type TwoFactorSetup,
  type TwoFactorStatus,
} from "@/lib/api";
import { copyText } from "@/lib/clipboard";
import { formatAgo, formatDate } from "@/lib/format";
import { useApi } from "@/lib/use-api";

import { CopyField } from "./copy-field";
import { TextField } from "./text-field";
import { Button, Card, Notice, Skeleton, StatusPill } from "./ui";

type Errors = Record<string, string | undefined>;

function fieldsOf(error: unknown): Errors | null {
  return error instanceof ApiError && Object.keys(error.fields).length > 0 ? error.fields : null;
}

function QrCode({ value }: { value: string }) {
  const path = useMemo(() => {
    const { data } = encode(value, { ecc: "M", border: 2 });
    const parts: string[] = [];
    data.forEach((row, y) =>
      row.forEach((dark, x) => {
        if (dark) parts.push(`M${x} ${y}h1v1h-1z`);
      }),
    );
    return { d: parts.join(""), size: data.length };
  }, [value]);
  return (
    <svg
      className="qr-code"
      viewBox={`0 0 ${path.size} ${path.size}`}
      role="img"
      aria-label="QR code for your authenticator app"
      shapeRendering="crispEdges"
    >
      <rect width={path.size} height={path.size} fill="#fff" />
      <path d={path.d} fill="#000" />
    </svg>
  );
}

function RecoveryCodes({ codes, onDone }: { codes: string[]; onDone: () => void }) {
  const [copied, setCopied] = useState(false);
  const text = codes.join("\n");

  async function copy() {
    const copied = await copyText(text);
    setCopied(copied);
    if (copied) window.setTimeout(() => setCopied(false), 1600);
  }

  function download() {
    const blob = new Blob([`Volrix Trade recovery codes\n\n${text}\n`], { type: "text/plain" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "volrix-recovery-codes.txt";
    link.click();
    URL.revokeObjectURL(url);
  }

  return (
    <Notice tone="warning" title="Save your recovery codes now">
      <p>
        Each code signs you in once if you lose your phone. This is the only time they&apos;re shown. Keep them
        somewhere safe, away from this computer.
      </p>
      <ul className="recovery-codes" aria-label="Recovery codes">
        {codes.map((code) => (
          <li key={code}>
            <code>{code}</code>
          </li>
        ))}
      </ul>
      <div className="form-actions form-actions-start">
        <Button size="sm" onClick={copy}>
          {copied ? "Copied" : "Copy all"}
        </Button>
        <Button size="sm" onClick={download}>
          Download .txt
        </Button>
        <Button size="sm" variant="primary" onClick={onDone}>
          I&apos;ve saved them
        </Button>
      </div>
    </Notice>
  );
}

export function CodeField({
  id,
  value,
  onChange,
  error,
  allowRecovery = false,
  autoFocus = false,
}: {
  id: string;
  value: string;
  onChange: (value: string) => void;
  error?: string;
  allowRecovery?: boolean;
  autoFocus?: boolean;
}) {
  return (
    <TextField
      id={id}
      label={allowRecovery ? "Authenticator or recovery code" : "6-digit code from the app"}
      inputMode={allowRecovery ? "text" : "numeric"}
      autoComplete="one-time-code"
      autoCapitalize="off"
      spellCheck={false}
      maxLength={allowRecovery ? 32 : 6}
      autoFocus={autoFocus}
      value={value}
      onChange={(event) => onChange(allowRecovery ? event.target.value : event.target.value.replace(/\D/g, ""))}
      error={error}
    />
  );
}

function SetupFlow({ onEnabled, onCancel }: { onEnabled: (codes: string[]) => void; onCancel: () => void }) {
  const [password, setPassword] = useState("");
  const [setup, setSetup] = useState<TwoFactorSetup | null>(null);
  const [code, setCode] = useState("");
  const [errors, setErrors] = useState<Errors>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function start(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    if (!password) {
      setErrors({ password: "Enter your password." });
      return;
    }
    setErrors({});
    setBusy(true);
    try {
      setSetup(await api<TwoFactorSetup>("/auth/2fa/setup", { body: { password } }));
      setPassword("");
    } catch (error) {
      const fields = fieldsOf(error);
      if (fields) setErrors(fields);
      else setFailure(toApiError(error, "Couldn't start the setup. Try again.").message);
    } finally {
      setBusy(false);
    }
  }

  async function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    if (code.length !== 6) {
      setErrors({ code: "Enter the 6-digit code your app shows." });
      return;
    }
    setErrors({});
    setBusy(true);
    try {
      const reply = await api<{ recovery_codes: string[] }>("/auth/2fa/enable", { body: { code } });
      onEnabled(reply.recovery_codes);
    } catch (error) {
      const fields = fieldsOf(error);
      if (fields) setErrors(fields);
      else setFailure(toApiError(error, "Couldn't turn on two-factor sign-in. Try again.").message);
      setCode("");
    } finally {
      setBusy(false);
    }
  }

  if (!setup) {
    return (
      <form className="form security-form" onSubmit={start} noValidate>
        <p className="field-hint">Confirm your password to set up an authenticator app.</p>
        <TextField
          id="two-factor-password"
          label="Password"
          type="password"
          autoComplete="current-password"
          autoFocus
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          error={errors.password}
        />
        {failure && <Notice tone="danger">{failure}</Notice>}
        <div className="form-actions form-actions-start">
          <Button variant="ghost" onClick={onCancel} disabled={busy}>
            Cancel
          </Button>
          <Button variant="primary" type="submit" busy={busy} busyLabel="Checking…">
            Continue
          </Button>
        </div>
      </form>
    );
  }

  return (
    <form className="form security-form security-setup" onSubmit={confirm} noValidate>
      <ol className="security-steps">
        <li>
          Open an authenticator app such as Google Authenticator, Microsoft Authenticator, 1Password or Authy, and
          scan this code.
        </li>
        <li>Enter the 6-digit code it shows. Setup expires in {Math.round(setup.expires_in / 60)} minutes.</li>
      </ol>
      <div className="security-qr">
        <QrCode value={setup.otpauth_url} />
        <div className="security-qr-key">
          <span className="field-hint">Can&apos;t scan? Enter this key in the app instead:</span>
          <CopyField value={setup.secret.replace(/(.{4})/g, "$1 ").trim()} label="Authenticator setup key" />
        </div>
      </div>
      <CodeField id="two-factor-code" value={code} onChange={setCode} error={errors.code} autoFocus />
      {failure && <Notice tone="danger">{failure}</Notice>}
      <div className="form-actions form-actions-start">
        <Button variant="ghost" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
        <Button variant="primary" type="submit" busy={busy} busyLabel="Turning on…">
          Turn on
        </Button>
      </div>
    </form>
  );
}

function ConfirmFlow({
  action,
  onDone,
  onCancel,
}: {
  action: "disable" | "renew";
  onDone: (codes: string[] | null) => void;
  onCancel: () => void;
}) {
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [errors, setErrors] = useState<Errors>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const disabling = action === "disable";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    const local: Errors = {};
    if (!password) local.password = "Enter your password.";
    if (!code.trim()) local.code = "Enter a code from your app or a recovery code.";
    setErrors(local);
    if (Object.keys(local).length > 0) return;
    setBusy(true);
    try {
      if (disabling) {
        await api<void>("/auth/2fa/disable", { body: { password, code } });
        onDone(null);
      } else {
        const reply = await api<{ recovery_codes: string[] }>("/auth/2fa/recovery-codes", {
          body: { password, code },
        });
        onDone(reply.recovery_codes);
      }
    } catch (error) {
      const fields = fieldsOf(error);
      if (fields) setErrors(fields);
      else setFailure(toApiError(error, "That didn't work. Try again.").message);
      setCode("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="form security-form" onSubmit={submit} noValidate>
      <p className="field-hint">
        {disabling
          ? "Signing in will need only your password. Confirm with your password and a code."
          : "Your current recovery codes stop working. Confirm with your password and a code."}
      </p>
      <TextField
        id="two-factor-confirm-password"
        label="Password"
        type="password"
        autoComplete="current-password"
        autoFocus
        value={password}
        onChange={(event) => setPassword(event.target.value)}
        error={errors.password}
      />
      <CodeField id="two-factor-confirm-code" value={code} onChange={setCode} error={errors.code} allowRecovery />
      {failure && <Notice tone="danger">{failure}</Notice>}
      <div className="form-actions form-actions-start">
        <Button variant="ghost" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
        <Button
          variant={disabling ? "danger" : "primary"}
          type="submit"
          busy={busy}
          busyLabel={disabling ? "Turning off…" : "Making codes…"}
        >
          {disabling ? "Turn off" : "Make new codes"}
        </Button>
      </div>
    </form>
  );
}

type Mode = "idle" | "setup" | "disable" | "renew";

export function TwoFactorCard({ onChanged }: { onChanged?: () => void }) {
  const status = useApi<TwoFactorStatus>("/auth/2fa");
  const [mode, setMode] = useState<Mode>("idle");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const enabled = status.data?.enabled ?? false;

  function finished(next: string[] | null, text: string) {
    setMode("idle");
    setCodes(next);
    setMessage(next ? null : text);
    status.reload();
    onChanged?.();
  }

  return (
    <Card
      title="Two-factor sign-in"
      description="Ask for a code from an authenticator app after your password. API tokens are not affected."
      actions={
        status.data && (
          <StatusPill tone={enabled ? "success" : "neutral"}>{enabled ? "On" : "Off"}</StatusPill>
        )
      }
    >
      {status.error && <Notice tone="danger">{status.error.message}</Notice>}
      {!status.data && !status.error && <Skeleton lines={2} />}
      {codes && <RecoveryCodes codes={codes} onDone={() => setCodes(null)} />}
      {message && <Notice tone="success">{message}</Notice>}
      {status.data && mode === "idle" && !codes && (
        <div className="settings-rows">
          <div className="settings-row" id="settings-two-factor" tabIndex={-1}>
            <div className="settings-row-text">
              <span className="settings-row-label">Authenticator app</span>
              <span className="field-hint">
                {enabled
                  ? `On since ${formatDate(status.data.enabled_at?.slice(0, 10))}. ${status.data.recovery_codes_left} recovery code${status.data.recovery_codes_left === 1 ? "" : "s"} left.`
                  : "Turning it on signs out every other session."}
              </span>
            </div>
            <span className="token-actions">
              {enabled ? (
                <>
                  <Button size="sm" variant="ghost" onClick={() => setMode("renew")}>
                    New recovery codes
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => setMode("disable")}>
                    Turn off
                  </Button>
                </>
              ) : (
                <Button size="sm" variant="primary" onClick={() => setMode("setup")}>
                  Set up
                </Button>
              )}
            </span>
          </div>
        </div>
      )}
      {mode === "setup" && (
        <SetupFlow
          onEnabled={(next) => finished(next, "Two-factor sign-in is on.")}
          onCancel={() => setMode("idle")}
        />
      )}
      {(mode === "disable" || mode === "renew") && (
        <ConfirmFlow
          action={mode}
          onDone={(next) => finished(next, "Two-factor sign-in is off.")}
          onCancel={() => setMode("idle")}
        />
      )}
    </Card>
  );
}

function SessionRow({ session, onRevoked }: { session: SignInSession; onRevoked: () => void }) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function revoke() {
    setBusy(true);
    setError(null);
    try {
      await api<void>(`/auth/sessions/${session.id}`, { method: "DELETE" });
      onRevoked();
    } catch (reason) {
      const apiError = toApiError(reason, "Couldn't sign out that session.");
      if (apiError.status === 404) onRevoked();
      else {
        setError(apiError.message);
        setBusy(false);
      }
    }
  }

  return (
    <li className="token-row">
      <span className="token-name">
        <span className="signin-title">
          {session.device}
          {session.current && <StatusPill tone="success">This browser</StatusPill>}
          {session.two_factor && <span className="signin-tag">2FA</span>}
        </span>
        <span className="muted" title={session.user_agent}>
          {session.ip || "Unknown address"} · signed in {formatDate(session.created_at.slice(0, 10))} · active{" "}
          {formatAgo(session.last_seen_at).toLowerCase()} · ends {formatDate(session.expires_at.slice(0, 10))}
        </span>
      </span>
      {!session.current && (
        <span className="token-actions">
          {confirming ? (
            <>
              <Button size="sm" variant="ghost" onClick={() => setConfirming(false)} disabled={busy}>
                Keep
              </Button>
              <Button size="sm" variant="danger" onClick={revoke} busy={busy} busyLabel="Signing out…">
                Sign out now
              </Button>
            </>
          ) : (
            <Button size="sm" variant="ghost" onClick={() => setConfirming(true)}>
              Sign out
            </Button>
          )}
        </span>
      )}
      {error && <p className="field-error token-error">{error}</p>}
    </li>
  );
}

export function SessionsCard() {
  const sessions = useApi<SignInSession[]>("/auth/sessions");
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const others = (sessions.data ?? []).filter((row) => !row.current).length;

  async function revokeOthers() {
    setBusy(true);
    setFailure(null);
    try {
      await api<{ revoked: number }>("/auth/sessions/revoke-others", { method: "POST" });
      setConfirming(false);
      sessions.setData((sessions.data ?? []).filter((row) => row.current));
    } catch (error) {
      setFailure(toApiError(error, "Couldn't sign out the other sessions.").message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card
      title="Signed-in sessions"
      description="Browsers signed in to this workspace. Signing one out ends it at once. API tokens are managed on the MCP page."
      actions={
        sessions.data &&
        others > 0 &&
        (confirming ? (
          <span className="token-actions">
            <Button size="sm" variant="ghost" onClick={() => setConfirming(false)} disabled={busy}>
              Keep
            </Button>
            <Button size="sm" variant="danger" onClick={revokeOthers} busy={busy} busyLabel="Signing out…">
              Sign out {others} other{others === 1 ? "" : "s"}
            </Button>
          </span>
        ) : (
          <Button size="sm" onClick={() => setConfirming(true)}>
            Sign out other sessions
          </Button>
        ))
      }
    >
      {(sessions.error || failure) && <Notice tone="danger">{failure ?? sessions.error?.message}</Notice>}
      {!sessions.data && !sessions.error && <Skeleton lines={3} />}
      {sessions.data && (
        <ul className="token-list signin-list" id="settings-sessions" tabIndex={-1}>
          {sessions.data.map((session) => (
            <SessionRow
              key={session.id}
              session={session}
              onRevoked={() => sessions.setData((sessions.data ?? []).filter((row) => row.id !== session.id))}
            />
          ))}
        </ul>
      )}
    </Card>
  );
}

export function SecurityPanel() {
  const [version, setVersion] = useState(0);
  return (
    <div className="security-panel">
      <TwoFactorCard onChanged={() => setVersion((value) => value + 1)} />
      <SessionsCard key={version} />
    </div>
  );
}
