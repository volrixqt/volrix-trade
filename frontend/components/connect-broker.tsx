"use client";

import { useState, type FormEvent } from "react";

import { ApiError, api, streamFlag, type Account, type Broker, type BrokerField, type StaticIp } from "@/lib/api";
import { formatCount } from "@/lib/format";

import { AppSection, AutoLoginSection, NameAndIpSection } from "./broker-fields";
import { BrokerMark } from "./broker-mark";
import { FormAlert } from "./form-alert";
import { chosenMethod, methodFields } from "./login-method";
import { TextField } from "./text-field";
import { Button } from "./ui";

type Errors = Record<string, string | undefined>;

export function ConnectBroker({
  initialBroker,
  brokers,
  serverIp,
  staticIps,
  defaultStaticIpId,
  onStaticIpSaved,
  onSaved,
  onBack,
  backLabel,
  compact = false,
}: {
  compact?: boolean;
  initialBroker?: string;
  brokers: Broker[];
  serverIp: string | null;
  staticIps: StaticIp[];
  defaultStaticIpId: number | null;
  onStaticIpSaved: (ip: StaticIp) => void;
  onSaved: (account: Account) => void;
  onBack: () => void;
  backLabel: string;
}) {
  const [brokerId, setBrokerId] = useState(
    brokers.find((item) => item.id === initialBroker)?.id ?? brokers[0]?.id ?? "",
  );
  const [picked, setPicked] = useState(!compact || brokers.some((item) => item.id === initialBroker));
  const [label, setLabel] = useState("");
  const [staticIpId, setStaticIpId] = useState<number | null>(defaultStaticIpId);
  const [methodId, setMethodId] = useState<string | null>(null);
  const [autoLogin, setAutoLogin] = useState(false);
  const [loginTime, setLoginTime] = useState("08:30");
  const [values, setValues] = useState<Record<string, string>>({});
  const [errors, setErrors] = useState<Errors>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const broker = brokers.find((item) => item.id === brokerId);
  if (!broker) return <FormAlert>No brokers are available.</FormAlert>;
  const method = chosenMethod(broker, methodId);
  const { app: appFields, auto: autoFields } = methodFields(broker, method);

  function chooseBroker(id: string) {
    setPicked(true);
    setBrokerId(id);
    setMethodId(null);
    setValues({});
    setErrors({});
    setFailure(null);
    setAutoLogin(false);
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!broker) return;
    setFailure(null);
    const found: Errors = {};
    const asked = [...appFields, ...(autoLogin ? autoFields : [])];
    for (const field of asked) {
      if (!values[field.key]?.trim()) found[`credentials.${field.key}`] = `Enter the ${field.label.toLowerCase()}.`;
    }
    setErrors(found);
    if (Object.values(found).some(Boolean)) return;
    const credentials = Object.fromEntries(
      asked.filter((field) => values[field.key]?.trim()).map((field) => [field.key, values[field.key].trim()]),
    );
    setSaving(true);
    try {
      const saved = await api<Account>("/accounts", {
        body: {
          broker: broker.id,
          label: label.trim() || broker.name,
          static_ip_id: staticIpId,
          login_method: method?.id ?? null,
          auto_login_enabled: autoLogin,
          auto_login_time: loginTime,
          credentials,
        },
      });
      onSaved(saved);
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      setErrors(apiError?.fields ?? {});
      setFailure(apiError?.message ?? "Couldn't add the broker. Try again.");
      setSaving(false);
    }
  }

  function field(item: BrokerField) {
    return (
      <TextField
        key={`${brokerId}-${item.key}`}
        id={`field-${item.key}`}
        label={item.label}
        type={item.secret ? "password" : "text"}
        autoComplete={item.secret ? "new-password" : "off"}
        spellCheck={false}
        placeholder={item.placeholder || undefined}
        tip={item.help || undefined}
        value={values[item.key] ?? ""}
        onChange={(event) => setValues((current) => ({ ...current, [item.key]: event.target.value }))}
        error={errors[`credentials.${item.key}`]}
      />
    );
  }

  return (
    <form className="connect" onSubmit={onSubmit} noValidate>
      {failure && <FormAlert>{failure}</FormAlert>}

      {compact && !picked && (
        <>
          <div className="broker-grid broker-grid-compact" role="radiogroup" aria-label="Broker">
            {brokers.map((item) => (
              <button
                key={item.id}
                type="button"
                role="radio"
                aria-checked={false}
                className="broker-chip"
                title={item.name}
                onClick={() => chooseBroker(item.id)}
              >
                <BrokerMark broker={item.id} size="sm" />
                <span className="broker-chip-text">
                  <span className="broker-chip-name">{item.name}</span>
                  <span className="broker-chip-meta">
                    {item.stream ? `Streams ${formatCount(item.stream.total)}` : "No market feed"}
                  </span>
                </span>
              </button>
            ))}
          </div>
          <div className="connect-actions">
            <Button variant="ghost" onClick={onBack}>
              {backLabel}
            </Button>
          </div>
        </>
      )}
      {compact && picked && (
        <div className="connect-picked">
          <BrokerMark broker={broker.id} size="sm" />
          <span className="connect-picked-name">{broker.name}</span>
          <button type="button" className="connect-picked-change" onClick={() => setPicked(false)}>
            Change
          </button>
        </div>
      )}
      {!(compact && !picked) && (
        <>
          <section className="connect-section" aria-labelledby="connect-broker-title" hidden={compact}>
            <h2 id="connect-broker-title" className="connect-title">
              Broker
            </h2>
            <div className="broker-grid" role="radiogroup" aria-labelledby="connect-broker-title">
              {brokers.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  role="radio"
                  aria-checked={item.id === brokerId}
                  className="broker-chip"
                  title={item.name}
                  onClick={() => chooseBroker(item.id)}
                >
                  <BrokerMark broker={item.id} size="sm" />
                  <span className="broker-chip-text">
                    <span className="broker-chip-name">{item.name}</span>
                    <span className="broker-chip-meta">
                      {item.stream
                        ? `${formatCount(item.stream.total)}${streamFlag(item.stream) ? "" : " symbols"}`
                        : "No market feed"}
                      {streamFlag(item.stream) && (
                        <span className="broker-chip-flag"> · {streamFlag(item.stream)}</span>
                      )}
                    </span>
                  </span>
                </button>
              ))}
            </div>
            <p className="connect-help">
              {broker.stream ? (
                <>
                  {broker.name} streams up to <strong>{formatCount(broker.stream.total)}</strong> {broker.stream.unit}{" "}
                  per account ({broker.stream.connections} × {formatCount(broker.stream.per_connection)}).
                  {!broker.stream.mcx && <> Crypto only: no NSE, BSE or MCX.</>}
                  {broker.stream.oi === "no" && <> No open interest in its stream: stream OI from another broker.</>}
                  {broker.stream.caution && <> {broker.stream.caution}</>}
                </>
              ) : (
                `${broker.name} has no market feed of its own; it uses the prices your other brokers stream.`
              )}
            </p>
          </section>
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
            name={
              <TextField
                id="label"
                label="Account name"
                autoComplete="off"
                placeholder={broker.name}
                value={label}
                onChange={(event) => setLabel(event.target.value)}
                error={errors.label}
              />
            }
            brokerName={broker.name}
            registers={!method?.code_login}
            staticIps={staticIps}
            serverIp={serverIp}
            value={staticIpId}
            onChange={setStaticIpId}
            onAdded={onStaticIpSaved}
            error={errors.static_ip_id}
          />

          <AutoLoginSection
            help={method?.auto_login_help ?? broker.auto_login_help}
            checked={autoLogin}
            onChange={setAutoLogin}
            time={loginTime}
            onTime={setLoginTime}
            timeError={errors.auto_login_time}
          >
            {autoFields.map(field)}
          </AutoLoginSection>

          <div className="connect-actions">
            <p className="connect-footnote">Credentials are stored encrypted.</p>
            <Button variant="ghost" onClick={onBack} disabled={saving}>
              {backLabel}
            </Button>
            <Button variant="primary" type="submit" busy={saving} busyLabel="Connecting…">
              Connect {broker.name}
            </Button>
          </div>
        </>
      )}
    </form>
  );
}
