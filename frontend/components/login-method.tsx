"use client";

import { useId, useState } from "react";

import { ApiError, api, type Account, type Broker, type BrokerField, type CodeChallenge, type LoginMethod } from "@/lib/api";

import { TextField } from "./text-field";
import { Button } from "./ui";

export function chosenMethod(broker: Broker | undefined, id: string | null): LoginMethod | undefined {
  return broker?.login_methods.find((method) => method.id === id) ?? broker?.login_methods[0];
}

export function methodFields(broker: Broker, method: LoginMethod | undefined): { app: BrokerField[]; auto: BrokerField[] } {
  const always = (field: BrokerField) => (method ? method.fields.includes(field.key) : field.group === "app");
  return {
    app: broker.fields.filter(always),
    auto: broker.fields.filter((field) => field.group === "auto_login" && !always(field)),
  };
}

export function LoginMethodPicker({
  broker,
  method,
  onChange,
}: {
  broker: Broker;
  method: LoginMethod | undefined;
  onChange: (id: string) => void;
}) {
  if (broker.login_methods.length < 2) return null;
  return (
    <div className="choice-grid route-grid" role="radiogroup" aria-label="Login method">
      {broker.login_methods.map((item) => (
        <button
          key={item.id}
          type="button"
          role="radio"
          aria-checked={item.id === method?.id}
          className="choice choice-stacked"
          onClick={() => onChange(item.id)}
        >
          <span className="choice-title">{item.name}</span>
          <span className="choice-help">{item.summary}</span>
        </button>
      ))}
    </div>
  );
}

export function CodeLogin({ account, onDone }: { account: Account; onDone: (account: Account) => void }) {
  const id = useId();
  const [password, setPassword] = useState("");
  const [challenge, setChallenge] = useState<CodeChallenge | null>(null);
  const [methodId, setMethodId] = useState("");
  const [code, setCode] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState<"start" | "send" | "finish" | null>(null);
  const [errors, setErrors] = useState<{ password?: string; code?: string }>({});
  const [failure, setFailure] = useState<string | null>(null);

  const path = `/accounts/${account.id}/login/code`;
  const saved = account.credentials_set.password;
  const method = challenge?.methods.find((item) => item.id === methodId);

  async function run(step: "start" | "send" | "finish", call: () => Promise<void>) {
    setBusy(step);
    setErrors({});
    setFailure(null);
    try {
      await call();
    } catch (error) {
      const known = error instanceof ApiError ? error : null;
      if (known?.fields.password || known?.fields.code) setErrors(known.fields);
      else setFailure(known?.message ?? `Couldn't reach ${account.broker_name}. Try again.`);
    } finally {
      setBusy(null);
    }
  }

  const start = () =>
    run("start", async () => {
      const next = await api<CodeChallenge>(`${path}/start`, { body: { password } });
      setChallenge(next);
      setMethodId(next.method);
      setCode("");
      setSent(false);
    });

  const send = () =>
    run("send", async () => {
      await api(`${path}/send`, { body: { request_id: challenge?.request_id } });
      setSent(true);
    });

  const finish = () =>
    run("finish", async () => {
      const updated = await api<Account>(`${path}/finish`, {
        body: { request_id: challenge?.request_id, method: methodId, code },
      });
      setPassword("");
      onDone(updated);
    });

  function restart() {
    setChallenge(null);
    setErrors({});
    setFailure(null);
  }

  return (
    <form
      className="nested-fields code-login"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (busy) return;
        void (challenge ? finish() : start());
      }}
    >
      {!challenge ? (
        <TextField
          id={`${id}-password`}
          label={`${account.broker_name} password`}
          type="password"
          autoComplete="off"
          placeholder={saved ? "Saved · leave empty to use it" : undefined}
          hint="Used for this login only. Volrix doesn't save it."
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          error={errors.password}
          autoFocus
        />
      ) : (
        <>
          {challenge.methods.length > 1 && (
            <div className="field">
              <label htmlFor={`${id}-method`}>Verify with</label>
              <select
                id={`${id}-method`}
                value={methodId}
                onChange={(event) => {
                  setMethodId(event.target.value);
                  setCode("");
                }}
              >
                {challenge.methods.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.label}
                  </option>
                ))}
              </select>
            </div>
          )}
          <TextField
            key={methodId}
            id={`${id}-code`}
            label={method?.label ?? "Verification code"}
            inputMode={method?.id === "pin" ? undefined : "numeric"}
            type={method?.id === "pin" ? "password" : "text"}
            autoComplete="one-time-code"
            hint={method?.sent && sent ? "Code sent by SMS and email." : method?.hint || undefined}
            value={code}
            onChange={(event) => setCode(event.target.value)}
            error={errors.code}
            autoFocus
          />
        </>
      )}
      {failure && (
        <p className="field-error" role="alert">
          {failure}
        </p>
      )}
      <div className="cd-buttons">
        {challenge ? (
          <>
            <Button
              size="sm"
              variant="primary"
              type="submit"
              busy={busy === "finish"}
              busyLabel="Logging in…"
              disabled={!code.trim() || busy !== null}
            >
              Log in
            </Button>
            {method?.sent && (
              <Button size="sm" onClick={send} busy={busy === "send"} busyLabel="Sending…" disabled={busy !== null}>
                {sent ? "Send again" : "Send code"}
              </Button>
            )}
            <Button size="sm" variant="ghost" onClick={restart} disabled={busy !== null}>
              Start over
            </Button>
          </>
        ) : (
          <Button
            size="sm"
            variant="primary"
            type="submit"
            busy={busy === "start"}
            busyLabel="Checking…"
            disabled={(!password.trim() && !saved) || busy !== null}
          >
            Continue
          </Button>
        )}
      </div>
    </form>
  );
}
