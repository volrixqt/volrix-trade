"use client";

import { useState, type FormEvent } from "react";

import { ApiError, api, type Account, type Broker, type BrokerField, type StaticIp } from "@/lib/api";
import { needsForce } from "@/lib/in-use";
import { useApi } from "@/lib/use-api";

import { BrokerMark } from "./broker-mark";
import { CopyField } from "./copy-field";
import { ConfirmDialog, type ConfirmSpec } from "./dashboard-kit";
import { FormAlert } from "./form-alert";
import { IpChoice } from "./connect-broker";
import { chosenMethod, LoginMethodPicker, methodFields } from "./login-method";
import { joinNames, proxyTypeName, StaticIpForm, staticIpState } from "./static-ips";
import { EyeButton, TextField } from "./text-field";
import { Button, StatusPill, Switch } from "./ui";

type Props = {
  brokers: Broker[];
  account?: Account;
  onSaved: (account: Account) => void;
  onCancel: () => void;
};

type Errors = Record<string, string | undefined>;

export const LOGIN_TIMES = Array.from({ length: 19 }, (_, index) => {
  const minutes = 7 * 60 + 30 + index * 5;
  return `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
});

export function AccountForm({ brokers, account, onSaved, onCancel }: Props) {
  const editing = account !== undefined;
  const [brokerId, setBrokerId] = useState(account?.broker ?? brokers[0]?.id ?? "");
  const [label, setLabel] = useState(account?.label ?? brokers[0]?.name ?? "");
  const [staticIpId, setStaticIpId] = useState<number | null>(account?.static_ip_id ?? null);
  const [addingIp, setAddingIp] = useState(false);
  const [methodId, setMethodId] = useState<string | null>(account?.login_method ?? null);
  const [autoLogin, setAutoLogin] = useState(account?.auto_login_enabled ?? false);
  const [loginTime, setLoginTime] = useState(account?.auto_login_time ?? "08:30");
  const [values, setValues] = useState<Record<string, string>>({});
  const [errors, setErrors] = useState<Errors>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [forcing, setForcing] = useState<ConfirmSpec | null>(null);
  const [revealed, setRevealed] = useState<Record<string, string> | null>(null);
  const [revealError, setRevealError] = useState<{ key: string; text: string } | null>(null);
  const [revealing, setRevealing] = useState<string | null>(null);
  const [visible, setVisible] = useState<Record<string, boolean>>({});
  const serverIp = useApi<{ ip: string }>("/network/public-ip");
  const staticIps = useApi<StaticIp[]>("/static-ips");

  const broker = brokers.find((item) => item.id === brokerId);
  if (!broker) return <FormAlert>This broker isn&apos;t supported.</FormAlert>;
  const method = chosenMethod(broker, methodId);
  const redirectLogin = method?.redirect_login ?? broker.redirect_login;
  const codeLogin = method?.code_login ?? false;
  const { app: appFields, auto: autoFields } = methodFields(broker, method);
  const chosenIp = staticIps.data?.find((item) => item.id === staticIpId);
  const sharedWith = chosenIp?.accounts.filter((item) => item.id !== account?.id) ?? [];
  const registerIp = chosenIp ? chosenIp.exit_ip : (serverIp.data?.ip ?? null);
  const isSaved = (field: BrokerField) =>
    Boolean(
      account && account.broker === broker.id && !account.credentials_error && account.credentials_set[field.key],
    );

  function chooseBroker(id: string) {
    setBrokerId(id);
    setMethodId(null);
    setVisible({});
    setValues({});
    setErrors({});
    if (!label || brokers.some((item) => item.name === label)) {
      setLabel(brokers.find((item) => item.id === id)?.name ?? "");
    }
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!broker) return;
    setFailure(null);
    const found: Errors = {};
    if (!label.trim()) found.label = "Enter a name for this account.";
    const required = [...appFields, ...(autoLogin ? autoFields : [])];
    for (const field of required) {
      if (!values[field.key]?.trim() && !isSaved(field)) {
        found[`credentials.${field.key}`] = `Enter the ${field.label.toLowerCase()}.`;
      }
    }
    setErrors(found);
    if (Object.values(found).some(Boolean)) return;

    const schedule = { auto_login_time: loginTime };
    const routeId = broker.simulated ? null : staticIpId;
    const credentials = Object.fromEntries(
      required.filter((field) => values[field.key]?.trim()).map((field) => [field.key, values[field.key].trim()]),
    );
    setSaving(true);
    const login_method = method?.id ?? null;
    const changes = { label, static_ip_id: routeId, login_method, auto_login_enabled: autoLogin, ...schedule, credentials };
    try {
      const saved = account
        ? await api<Account>(`/accounts/${account.id}`, { method: "PATCH", body: changes })
        : await api<Account>("/accounts", {
            body: {
              broker: broker.id,
              label,
              static_ip_id: routeId,
              login_method,
              auto_login_enabled: autoLogin,
              ...schedule,
              credentials,
            },
          });
      onSaved(saved);
    } catch (error) {
      if (account && needsForce(error)) {
        setSaving(false);
        setForcing({
          title: `Save ${account.label} anyway?`,
          lines: [error.message],
          confirm: "Do it anyway",
          danger: true,
          run: async () => {
            onSaved(
              await api<Account>(`/accounts/${account.id}`, { method: "PATCH", body: { ...changes, force: true } }),
            );
            return { text: "Saved." };
          },
        });
        return;
      }
      const apiError = error instanceof ApiError ? error : null;
      setErrors(apiError?.fields ?? {});
      setFailure(apiError?.message ?? "Couldn't save the account. Try again.");
      setSaving(false);
    }
  }

  async function toggleEye(item: BrokerField, loadSaved: boolean) {
    if (!loadSaved) {
      setVisible((current) => ({ ...current, [item.key]: !current[item.key] }));
      return;
    }
    if (!account || revealing) return;
    setRevealing(item.key);
    setRevealError(null);
    try {
      const { credentials } = await api<{ credentials: Record<string, string> }>(
        `/accounts/${account.id}/credentials/reveal`,
        { method: "POST" },
      );
      setValues((current) => ({ ...credentials, ...current }));
      setRevealed(credentials);
      setVisible((current) => ({ ...current, [item.key]: true }));
    } catch (error) {
      const text = error instanceof ApiError ? error.message : "Couldn't show the saved values.";
      setRevealError({ key: item.key, text });
    } finally {
      setRevealing(null);
    }
  }

  function field(item: BrokerField) {
    const key = `credentials.${item.key}`;
    const saved = isSaved(item);
    const id = `field-${item.key}`;
    const shown = Boolean(visible[item.key]);
    const loadSaved = saved && !revealed && values[item.key] === undefined;
    const hintId = item.help ? `${id}-hint` : undefined;
    const errorId = errors[key] ? `${id}-error` : undefined;
    return (
      <div key={item.key} className="field">
        <label htmlFor={id}>{item.label}</label>
        <div className={item.secret || loadSaved ? "eye-input" : undefined}>
          <input
            id={id}
            name={id}
            type={item.secret && !shown ? "password" : "text"}
            autoComplete={item.secret ? "new-password" : "off"}
            data-1p-ignore
            data-lpignore="true"
            data-form-type="other"
            spellCheck={false}
            placeholder={saved && !revealed ? "Saved · enter a new value to replace it" : item.placeholder || undefined}
            value={values[item.key] ?? ""}
            onChange={(event) => setValues((current) => ({ ...current, [item.key]: event.target.value }))}
            aria-invalid={errors[key] ? true : undefined}
            aria-describedby={[errorId, hintId].filter(Boolean).join(" ") || undefined}
          />
          {(item.secret || loadSaved) && (
            <EyeButton
              id={id}
              label={item.label}
              shown={shown}
              saved={loadSaved}
              onToggle={() => void toggleEye(item, loadSaved)}
              disabled={revealing !== null}
              busy={revealing === item.key}
            />
          )}
        </div>
        {revealError?.key === item.key && <p className="field-error">{revealError.text}</p>}
        {errors[key] ? (
          <p id={errorId} className="field-error">
            {errors[key]}
          </p>
        ) : (
          item.help && (
            <p id={hintId} className="field-hint">
              {item.help}
            </p>
          )
        )}
      </div>
    );
  }

  return (
    <form className="form form-wide conn-account-form" onSubmit={onSubmit} noValidate>
      {failure && <FormAlert>{failure}</FormAlert>}
      {account?.credentials_error && (
        <FormAlert>Saved credentials can&apos;t be read with the current encryption key. Enter them again.</FormAlert>
      )}
      {!editing && (
        <fieldset className="form-section">
          <legend>Broker</legend>
          <div className="choice-grid conn-broker-picker" role="radiogroup" aria-label="Broker">
            {brokers.map((item) => (
              <button
                key={item.id}
                type="button"
                role="radio"
                aria-checked={item.id === brokerId}
                className="choice"
                onClick={() => chooseBroker(item.id)}
              >
                <BrokerMark broker={item.id} />
                <span className="choice-name">{item.name}</span>
              </button>
            ))}
          </div>
        </fieldset>
      )}

      <fieldset className="form-section">
        <legend>Account</legend>
        <TextField
          id="label"
          label="Name"
          hint="Shown across Volrix, e.g. “Kite – personal”."
          value={label}
          onChange={(event) => setLabel(event.target.value)}
          error={errors.label}
          autoComplete="off"
        />
      </fieldset>

      {broker.simulated ? (
        <fieldset className="form-section">
          <legend>How it works</legend>
          <p className="section-help">{broker.console_help}</p>
        </fieldset>
      ) : (
        <>
          <fieldset className="form-section">
            <legend>{redirectLogin ? "API app" : "Login"}</legend>
            <LoginMethodPicker
              broker={broker}
              method={method}
              onChange={(id) => {
                setMethodId(id);
                setErrors({});
              }}
            />
            <p className="section-help">
              {method?.console_help ?? broker.console_help}{" "}
              {!codeLogin && (
                <a href={broker.console_url} target="_blank" rel="noreferrer">
                  Open developer console ↗
                </a>
              )}
            </p>
            {appFields.length > 0 && <div className="conn-credentials">{appFields.map(field)}</div>}
            {redirectLogin && (
              <div className="field">
                <span className="field-label">Redirect URL</span>
                <CopyField value={broker.redirect_url} label="Redirect URL" />
                <p className="field-hint">{broker.redirect_help}</p>
              </div>
            )}
          </fieldset>

          <fieldset className="form-section">
            <legend>Static IP</legend>
            <div className="connect-head conn-ip-head">
              <p className="section-help">
                Brokers only accept API orders from the IP registered in your app. Pick where this account&apos;s{" "}
                {broker.name} calls come from.
              </p>
              {!addingIp && (
                <Button size="sm" variant="ghost" onClick={() => setAddingIp(true)}>
                  + Add static IP
                </Button>
              )}
            </div>
            <div className="ip-list ip-list-choice" role="radiogroup" aria-label="Static IP for this account">
              <IpChoice
                checked={staticIpId === null}
                onSelect={() => setStaticIpId(null)}
                name="This server"
                meta="Detected automatically"
                address={serverIp.data?.ip ?? null}
              />
              {staticIps.data?.map((item) => {
                const state = staticIpState(item);
                return (
                  <IpChoice
                    key={item.id}
                    checked={staticIpId === item.id}
                    onSelect={() => setStaticIpId(item.id)}
                    name={item.label}
                    meta={`${proxyTypeName(item.type)} · ${item.host}:${item.port}`}
                    monoMeta
                    address={item.exit_ip}
                    status={<StatusPill tone={state.tone}>{state.label}</StatusPill>}
                  />
                );
              })}
            </div>
            {errors.static_ip_id && <p className="field-error">{errors.static_ip_id}</p>}
            {staticIps.error && <p className="field-error">{staticIps.error.message}</p>}
            {chosenIp?.last_error && <p className="field-error">{chosenIp.last_error}</p>}
            {registerIp && !codeLogin && (
              <p className="field-hint">
                Register <span className="mono">{registerIp}</span> as the static IP in your {broker.name} API app.
              </p>
            )}
            {sharedWith.length > 0 && (
              <p className="field-hint">
                {joinNames(sharedWith.map((item) => `“${item.label}”`))} also {sharedWith.length === 1 ? "uses" : "use"}{" "}
                this IP. Exchanges allow accounts to share a static IP only within a family (you, your spouse and
                dependent children or parents).
              </p>
            )}
            {addingIp && (
              <StaticIpForm
                onSaved={(saved) => {
                  staticIps.setData([...(staticIps.data ?? []), saved]);
                  setStaticIpId(saved.id);
                  setAddingIp(false);
                }}
                onCancel={() => setAddingIp(false)}
              />
            )}
          </fieldset>

          <fieldset className="form-section">
            <legend>Automatic login</legend>
            <Switch
              id="auto-login"
              checked={autoLogin}
              onChange={setAutoLogin}
              label="Log in automatically"
              description={method?.auto_login_help ?? broker.auto_login_help}
            />
            {autoLogin && (
              <div className="nested-fields">
                {autoFields.length > 0 && <div className="conn-credentials">{autoFields.map(field)}</div>}
                <div className="field">
                  <label htmlFor="auto-login-time">Daily login time (IST)</label>
                  <select
                    id="auto-login-time"
                    value={loginTime}
                    onChange={(event) => setLoginTime(event.target.value)}
                    aria-invalid={errors.auto_login_time ? true : undefined}
                    aria-describedby={errors.auto_login_time ? "auto-login-time-error" : "auto-login-time-hint"}
                  >
                    {(LOGIN_TIMES.includes(loginTime) ? LOGIN_TIMES : [loginTime, ...LOGIN_TIMES]).map((time) => (
                      <option key={time} value={time}>
                        {time}
                      </option>
                    ))}
                  </select>
                  {errors.auto_login_time ? (
                    <p id="auto-login-time-error" className="field-error">
                      {errors.auto_login_time}
                    </p>
                  ) : (
                    <p id="auto-login-time-hint" className="field-hint">
                      Volrix logs in at this time, between 07:30 and 09:00, on every trading day in the market calendar.
                      Weekends and holidays are skipped unless you add a trading day.
                    </p>
                  )}
                </div>
              </div>
            )}
            {account?.auto_login_enabled && !autoLogin && autoFields.length > 0 && (
              <p className="field-hint">Saving with this off deletes the saved login details.</p>
            )}
          </fieldset>

          <p className="footnote">
            Credentials are encrypted before they&apos;re stored. The eye on a saved field shows its value.
          </p>
        </>
      )}
      <div className="form-actions">
        <Button variant="ghost" onClick={onCancel} disabled={saving}>
          Cancel
        </Button>
        <Button variant="primary" type="submit" busy={saving} busyLabel="Saving…">
          {editing ? "Save changes" : "Add account"}
        </Button>
      </div>
      {forcing && <ConfirmDialog spec={forcing} onClose={() => setForcing(null)} onDone={() => undefined} />}
    </form>
  );
}
