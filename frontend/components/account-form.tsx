"use client";

import { useState, type FormEvent } from "react";

import { ApiError, api, type Account, type Broker, type BrokerField, type StaticIp } from "@/lib/api";
import { needsForce } from "@/lib/in-use";
import { useApi } from "@/lib/use-api";

import { AppSection, AutoLoginSection, NameAndIpSection } from "./broker-fields";
import { ConfirmDialog, type ConfirmSpec } from "./dashboard-kit";
import { FormAlert } from "./form-alert";
import { chosenMethod, methodFields } from "./login-method";
import { EyeButton, FieldLabel, TextField } from "./text-field";
import { Button } from "./ui";

type Props = {
  broker: Broker;
  account: Account;
  onSaved: (account: Account) => void;
  onCancel: () => void;
};

type Errors = Record<string, string | undefined>;

export function AccountForm({ broker, account, onSaved, onCancel }: Props) {
  const [label, setLabel] = useState(account.label);
  const [staticIpId, setStaticIpId] = useState<number | null>(account.static_ip_id);
  const [methodId, setMethodId] = useState<string | null>(account.login_method);
  const [autoLogin, setAutoLogin] = useState(account.auto_login_enabled);
  const [loginTime, setLoginTime] = useState(account.auto_login_time);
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

  const method = chosenMethod(broker, methodId);
  const { app: appFields, auto: autoFields } = methodFields(broker, method);
  const isSaved = (field: BrokerField) => !account.credentials_error && account.credentials_set[field.key];

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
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

    const credentials = Object.fromEntries(
      required.filter((field) => values[field.key]?.trim()).map((field) => [field.key, values[field.key].trim()]),
    );
    const changes = {
      label,
      static_ip_id: broker.simulated ? null : staticIpId,
      login_method: method?.id ?? null,
      auto_login_enabled: autoLogin,
      auto_login_time: loginTime,
      credentials,
    };
    setSaving(true);
    try {
      onSaved(await api<Account>(`/accounts/${account.id}`, { method: "PATCH", body: changes }));
    } catch (error) {
      if (needsForce(error)) {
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
    if (revealing) return;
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
    const errorId = errors[key] ? `${id}-error` : undefined;
    return (
      <div key={item.key} className="field">
        <FieldLabel htmlFor={id} label={item.label} tip={item.help || undefined} />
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
            placeholder={saved && !revealed ? "Saved · type to replace" : item.placeholder || undefined}
            value={values[item.key] ?? ""}
            onChange={(event) => setValues((current) => ({ ...current, [item.key]: event.target.value }))}
            aria-invalid={errors[key] ? true : undefined}
            aria-describedby={errorId}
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
        {errors[key] && (
          <p id={errorId} className="field-error">
            {errors[key]}
          </p>
        )}
      </div>
    );
  }

  const name = (
    <TextField
      id="label"
      label="Account name"
      value={label}
      onChange={(event) => setLabel(event.target.value)}
      error={errors.label}
      autoComplete="off"
    />
  );

  return (
    <form className="connect" onSubmit={onSubmit} noValidate>
      {failure && <FormAlert>{failure}</FormAlert>}
      {account.credentials_error && (
        <FormAlert>Saved credentials can&apos;t be read with the current encryption key. Enter them again.</FormAlert>
      )}
      {broker.simulated ? (
        <section className="connect-section">
          <div className="connect-grid">{name}</div>
        </section>
      ) : (
        <>
          <AppSection
            broker={broker}
            method={method}
            onMethod={(id) => {
              setMethodId(id);
              setErrors({});
            }}
          >
            {appFields.map(field)}
          </AppSection>
          <NameAndIpSection
            name={name}
            brokerName={broker.name}
            registers={!method?.code_login}
            staticIps={staticIps.data ?? []}
            serverIp={serverIp.data?.ip ?? null}
            value={staticIpId}
            onChange={setStaticIpId}
            onAdded={(saved) => staticIps.setData([...(staticIps.data ?? []), saved])}
            accountId={account.id}
            error={errors.static_ip_id ?? staticIps.error?.message}
          />
          <AutoLoginSection
            help={method?.auto_login_help ?? broker.auto_login_help}
            checked={autoLogin}
            onChange={setAutoLogin}
            time={loginTime}
            onTime={setLoginTime}
            timeError={errors.auto_login_time}
            note={
              account.auto_login_enabled && !autoLogin && autoFields.length > 0
                ? "Saving with this off deletes the saved login details."
                : undefined
            }
          >
            {autoFields.map(field)}
          </AutoLoginSection>
        </>
      )}
      <div className="connect-actions">
        <Button variant="ghost" onClick={onCancel} disabled={saving}>
          Cancel
        </Button>
        <Button variant="primary" type="submit" busy={saving} busyLabel="Saving…">
          Save changes
        </Button>
      </div>
      {forcing && <ConfirmDialog spec={forcing} onClose={() => setForcing(null)} onDone={() => undefined} />}
    </form>
  );
}
