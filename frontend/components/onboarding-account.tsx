"use client";

import Link from "next/link";
import { useEffect, useEffectEvent, useId, useState } from "react";

import { ApiError, api, type Account, type Broker } from "@/lib/api";

import { AccountForm } from "./account-form";
import { LoginProblem, type Problem } from "./account-status";
import { BrokerMark } from "./broker-mark";
import { CodeLogin } from "./login-method";
import { Button, StatusPill, type Tone } from "./ui";

const POLL_MS = 3000;

function sessionState(account: Account, failed: boolean): { tone: Tone; label: string } {
  if (account.session.status === "active") return { tone: "success", label: "Logged in" };
  if (failed) return { tone: "danger", label: "Login failed" };
  if (account.session.status === "expired") return { tone: "warning", label: "Expired" };
  return { tone: "neutral", label: "Not logged in" };
}

export function ConnectedAccounts({
  accounts,
  brokers,
  editingId,
  onEdit,
  onChange,
}: {
  accounts: Account[];
  brokers: Broker[] | undefined;
  editingId: number | null;
  onEdit: (id: number | null) => void;
  onChange: (account: Account) => void;
}) {
  const [saves, setSaves] = useState(0);
  const brokerOf = (account: Account) => brokers?.find((item) => item.id === account.broker);
  const editing = accounts.find((account) => account.id === editingId);
  const editingBroker = editing && brokerOf(editing);
  if (accounts.length === 0) return null;
  return (
    <>
      <ul className="ip-list ip-list-connected" hidden={editing !== undefined}>
        {accounts.map((account) => (
          <OnboardingAccount
            key={`${account.id}-${saves}`}
            account={account}
            broker={brokerOf(account)}
            onChange={onChange}
            onEdit={brokers && (() => onEdit(account.id))}
          />
        ))}
      </ul>
      {editing && editingBroker && (
        <AccountForm
          key={editing.id}
          broker={editingBroker}
          account={editing}
          onSaved={(saved) => {
            onChange(saved);
            setSaves(saves + 1);
            onEdit(null);
          }}
          onCancel={() => onEdit(null)}
        />
      )}
    </>
  );
}

function OnboardingAccount({
  account,
  broker,
  onChange,
  onEdit,
}: {
  account: Account;
  broker: Broker | undefined;
  onChange: (account: Account) => void;
  onEdit?: () => void;
}) {
  const pasteId = useId();
  const [busy, setBusy] = useState<"login" | "paste" | null>(null);
  const [waiting, setWaiting] = useState(false);
  const [coding, setCoding] = useState(false);
  const [pasted, setPasted] = useState("");
  const [pasteError, setPasteError] = useState<string | undefined>();
  const [failure, setFailure] = useState<Problem | null>(null);

  const active = account.session.status === "active";
  const simulated = broker?.simulated ?? false;
  const redirectLogin = account.redirect_login;
  const codeLogin = account.code_login;
  const automatic = account.auto_login_enabled || !(redirectLogin || codeLogin);
  const brokerName = account.broker_name;
  const address = simulated ? "Simulated" : (account.static_ip?.exit_ip ?? account.server_ip ?? "");
  const problem = active ? null : (failure ?? (account.last_error ? { text: account.last_error } : null));
  const state = sessionState(account, problem !== null);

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
      setFailure(
        reason instanceof ApiError
          ? { text: reason.summary, said: reason.failure?.said }
          : { text: `Couldn't log in to ${brokerName}. Try again.` },
      );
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
          <>
            {onEdit && (
              <Button
                size="sm"
                variant="ghost"
                onClick={onEdit}
                disabled={busy !== null}
                aria-label={`Edit ${account.label}`}
              >
                Edit
              </Button>
            )}
            <Button
              size="sm"
              variant="primary"
              onClick={() => (codeLogin && !automatic ? setCoding(!coding) : void login())}
              busy={busy === "login"}
              busyLabel={automatic ? "Logging in…" : "Opening…"}
              disabled={busy !== null}
              aria-label={`Log in to ${brokerName}`}
            >
              {waiting ? "Open again ↗" : automatic || codeLogin ? "Log in" : "Log in ↗"}
            </Button>
          </>
        )}
      </span>
      {problem && !waiting && (
        <div className="account-row-note account-row-error">
          <LoginProblem problem={problem} brokerName={brokerName} />
          {automatic && redirectLogin && (
            <Button size="sm" variant="ghost" onClick={() => login("manual")} disabled={busy !== null}>
              Log in on {brokerName} ↗
            </Button>
          )}
          {automatic && codeLogin && !coding && (
            <Button size="sm" variant="ghost" onClick={() => setCoding(true)} disabled={busy !== null}>
              Log in with a code
            </Button>
          )}
        </div>
      )}
      {coding && !active && (
        <div className="account-row-note">
          <CodeLogin
            account={account}
            onDone={(updated) => {
              setCoding(false);
              setFailure(null);
              onChange(updated);
            }}
          />
        </div>
      )}
      {waiting && !active && (
        <div className="account-row-note account-row-waiting">
          <p className="field-hint" aria-live="polite">
            <span className="spinner" aria-hidden="true" /> Finish logging in on the {brokerName} tab.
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
