"use client";

import Link from "next/link";
import { useEffect, useEffectEvent, useId, useState } from "react";

import { ApiError, api, type Account, type Broker } from "@/lib/api";

import { BrokerMark } from "./broker-mark";
import { Button, StatusPill, type Tone } from "./ui";

const POLL_MS = 3000;

function sessionState(account: Account, error: string | null): { tone: Tone; label: string } {
  if (account.session.status === "active") return { tone: "success", label: "Logged in" };
  if (error) return { tone: "danger", label: "Login failed" };
  if (account.session.status === "expired") return { tone: "warning", label: "Expired" };
  return { tone: "neutral", label: "Not logged in" };
}

export function OnboardingAccount({
  account,
  broker,
  onChange,
}: {
  account: Account;
  broker: Broker | undefined;
  onChange: (account: Account) => void;
}) {
  const pasteId = useId();
  const [busy, setBusy] = useState<"login" | "paste" | null>(null);
  const [waiting, setWaiting] = useState(false);
  const [pasted, setPasted] = useState("");
  const [pasteError, setPasteError] = useState<string | undefined>();
  const [failure, setFailure] = useState<string | null>(null);

  const active = account.session.status === "active";
  const simulated = broker?.simulated ?? false;
  const redirectLogin = broker?.redirect_login ?? true;
  const automatic = account.auto_login_enabled || !redirectLogin;
  const brokerName = account.broker_name;
  const address = simulated ? "Simulated" : (account.static_ip?.exit_ip ?? account.server_ip ?? "");
  const error = failure ?? (!active ? account.last_error : null);
  const state = sessionState(account, error);

  const refresh = useEffectEvent(async () => {
    if (document.visibilityState !== "visible") return;
    try {
      const latest = await api<Account>(`/accounts/${account.id}`);
      onChange(latest);
      if (latest.session.status === "active") setWaiting(false);
    } catch {
      return;
    }
  });

  useEffect(() => {
    if (!waiting) return;
    const timer = window.setInterval(() => void refresh(), POLL_MS);
    const onReturn = () => void refresh();
    window.addEventListener("focus", onReturn);
    document.addEventListener("visibilitychange", onReturn);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", onReturn);
      document.removeEventListener("visibilitychange", onReturn);
    };
  }, [waiting]);

  async function login(mode: "auto" | "manual" = automatic ? "auto" : "manual") {
    setFailure(null);
    setBusy("login");
    try {
      if (mode === "auto") {
        onChange(await api<Account>(`/accounts/${account.id}/login/auto`, { method: "POST" }));
        return;
      }
      const { url } = await api<{ url: string }>(`/accounts/${account.id}/login/manual`, { method: "POST" });
      const tab = window.open(url, "_blank");
      if (tab) {
        tab.opener = null;
        setWaiting(true);
      } else {
        window.location.assign(url);
      }
    } catch (reason) {
      setFailure(reason instanceof ApiError ? reason.message : `Couldn't log in to ${brokerName}. Try again.`);
    } finally {
      setBusy(null);
    }
  }

  async function finishPasted() {
    setPasteError(undefined);
    setBusy("paste");
    try {
      onChange(await api<Account>(`/accounts/${account.id}/login/paste`, { body: { url: pasted.trim() } }));
      setWaiting(false);
      setPasted("");
    } catch (reason) {
      if (reason instanceof ApiError && reason.fields.url) setPasteError(reason.fields.url);
      else setPasteError(reason instanceof ApiError ? reason.message : "Couldn't finish the login.");
    } finally {
      setBusy(null);
    }
  }

  return (
    <li className="ip-row account-row">
      <BrokerMark broker={account.broker} size="sm" />
      <span className="ip-name">
        {account.label}
        <span className={simulated ? "ip-meta" : "ip-meta mono"}>{address}</span>
      </span>
      <span className="ip-status">
        <StatusPill tone={state.tone}>{state.label}</StatusPill>
      </span>
      <span className="ip-action">
        {active ? (
          <Link href={`/connections/brokers/${account.id}`} className="button button-ghost button-sm">
            Details
          </Link>
        ) : (
          <Button
            size="sm"
            variant="primary"
            onClick={() => login()}
            busy={busy === "login"}
            busyLabel={automatic ? "Logging in…" : "Opening…"}
            disabled={busy !== null}
            aria-label={`Log in to ${brokerName}`}
          >
            {waiting ? "Open again ↗" : automatic ? "Log in" : "Log in ↗"}
          </Button>
        )}
      </span>
      {error && !waiting && (
        <div className="account-row-note account-row-error">
          <p className="text-danger">{error}</p>
          {automatic && redirectLogin && (
            <Button size="sm" variant="ghost" onClick={() => login("manual")} disabled={busy !== null}>
              Log in on {brokerName} ↗
            </Button>
          )}
        </div>
      )}
      {waiting && !active && (
        <div className="account-row-note account-row-waiting">
          <p className="field-hint" aria-live="polite">
            <span className="spinner" aria-hidden="true" /> Finish logging in on the {brokerName} tab. This row updates
            on its own.
          </p>
          <div className="account-paste">
            <label htmlFor={pasteId} className="visually-hidden">
              Address the {brokerName} tab ended on
            </label>
            <input
              id={pasteId}
              placeholder={`Didn't come back? Paste the address the ${brokerName} tab ended on`}
              autoComplete="off"
              spellCheck={false}
              value={pasted}
              onChange={(event) => setPasted(event.target.value)}
              aria-invalid={pasteError ? true : undefined}
            />
            <Button
              size="sm"
              onClick={finishPasted}
              busy={busy === "paste"}
              busyLabel="Finishing…"
              disabled={!pasted.trim() || busy !== null}
            >
              Finish
            </Button>
          </div>
          {pasteError && <p className="field-error">{pasteError}</p>}
        </div>
      )}
    </li>
  );
}
