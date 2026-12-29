"use client";

import { useId, useState, type FormEvent, type ReactNode } from "react";

import { ApiError, api, streamFlag, type Account, type Broker, type BrokerField, type StaticIp } from "@/lib/api";
import { copyText } from "@/lib/clipboard";
import { formatCount } from "@/lib/format";

import { LOGIN_TIMES } from "./account-form";
import { BrokerMark } from "./broker-mark";
import { CopyField } from "./copy-field";
import { FormAlert } from "./form-alert";
import { chosenMethod, LoginMethodPicker, methodFields } from "./login-method";
import { proxyTypeName, StaticIpForm, staticIpState } from "./static-ips";
import { TextField } from "./text-field";
import { Button, StatusPill } from "./ui";

type Errors = Record<string, string | undefined>;

export function CopyIcon({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    const copied = await copyText(value);
    setCopied(copied);
    if (copied) window.setTimeout(() => setCopied(false), 1600);
  }

  return (
    <button
      type="button"
      className="copy-icon"
      onClick={copy}
      aria-label={copied ? "Copied" : label}
      title={copied ? "Copied" : label}
      data-copied={copied || undefined}
    >
      <svg
        viewBox="0 0 24 24"
        width="14"
        height="14"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
      >
        {copied ? (
          <path d="M20 6 9 17l-5-5" />
        ) : (
          <>
            <rect x="9" y="9" width="12" height="12" rx="2" />
            <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
          </>
        )}
      </svg>
    </button>
  );
}

export function IpChoice({
  checked,
  onSelect,
  name,
  meta,
  monoMeta = false,
  address,
  status,
}: {
  checked: boolean;
  onSelect: () => void;
  name: string;
  meta: string;
  monoMeta?: boolean;
  address: string | null;
  status?: ReactNode;
}) {
  const id = useId();
  return (
    <div
      className="ip-row"
      data-checked={checked || undefined}
      onClick={(event) => {
        if (!(event.target instanceof Element && event.target.closest("button, input"))) onSelect();
      }}
    >
      <input id={id} type="radio" name="connect-static-ip" className="ip-radio" checked={checked} onChange={onSelect} />
      <label htmlFor={id} className="ip-name">
        {name}
        <span className={monoMeta ? "ip-meta mono" : "ip-meta"}>{meta}</span>
      </label>
      <span className="ip-address">
        <span className="mono">{address ?? "—"}</span>
        {address && <CopyIcon value={address} label={`Copy ${address}`} />}
      </span>
      <span className="ip-status">{status}</span>
    </div>
  );
}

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
  const [ipOpen, setIpOpen] = useState(!compact);
  const [label, setLabel] = useState("");
  const [staticIpId, setStaticIpId] = useState<number | null>(defaultStaticIpId);
  const [addingIp, setAddingIp] = useState(false);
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
  const redirectLogin = method?.redirect_login ?? broker.redirect_login;
  const codeLogin = method?.code_login ?? false;
  const { app: appFields, auto: autoFields } = methodFields(broker, method);
  const chosenIp = staticIps.find((ip) => ip.id === staticIpId);
  const registerIp = chosenIp ? chosenIp.exit_ip : serverIp;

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
          static_ip_id: broker.simulated ? null : staticIpId,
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
        hint={item.help || undefined}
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
          <section
            className={compact ? "connect-section connect-section-first" : "connect-section connect-section-name"}
          >
            <div className="connect-grid">
              <div className="field">
                <label htmlFor="label">
                  Account name <span className="field-optional">Optional</span>
                </label>
                <input
                  id="label"
                  name="label"
                  autoComplete="off"
                  placeholder={broker.name}
                  value={label}
                  onChange={(event) => setLabel(event.target.value)}
                  aria-invalid={errors.label ? true : undefined}
                  aria-describedby={errors.label ? "label-error" : "label-hint"}
                />
                {errors.label ? (
                  <p id="label-error" className="field-error">
                    {errors.label}
                  </p>
                ) : (
                  <p id="label-hint" className="field-hint">
                    Shown across Volrix, e.g. “Kite – personal”.
                  </p>
                )}
              </div>
            </div>
          </section>

          {broker.simulated ? (
            <section className="connect-section">
              <p className="connect-help">{broker.console_help}</p>
            </section>
          ) : (
            <>
              <section className="connect-section" aria-labelledby="connect-app-title">
                <div className="connect-head">
                  <h2 id="connect-app-title" className="connect-title">
                    {redirectLogin ? "API app" : "Login"}
                  </h2>
                  {!codeLogin && (
                    <a href={broker.console_url} target="_blank" rel="noreferrer" className="connect-link">
                      Developer console ↗
                    </a>
                  )}
                </div>
                <LoginMethodPicker
                  broker={broker}
                  method={method}
                  onChange={(id) => {
                    setMethodId(id);
                    setErrors({});
                  }}
                />
                <p className="connect-help">{method?.console_help ?? broker.console_help}</p>
                <div className="connect-grid">{appFields.map(field)}</div>
                {redirectLogin && (
                  <div className="field">
                    <span className="field-label">Redirect URL</span>
                    <CopyField value={broker.redirect_url} label="Redirect URL" />
                    <p className="field-hint">{broker.redirect_help}</p>
                  </div>
                )}
              </section>

              <section className="connect-section" aria-labelledby="connect-ip-title">
                <div className="connect-head">
                  <h2 id="connect-ip-title" className="connect-title">
                    Static IP
                  </h2>
                  {ipOpen ? (
                    !addingIp && (
                      <Button size="sm" variant="ghost" onClick={() => setAddingIp(true)}>
                        + Add static IP
                      </Button>
                    )
                  ) : (
                    <Button size="sm" variant="ghost" onClick={() => setIpOpen(true)}>
                      Change
                    </Button>
                  )}
                </div>
                {!ipOpen && (
                  <div className="ip-list ip-list-manage">
                    <div className="ip-row">
                      <span className="ip-name">
                        {chosenIp ? chosenIp.label : "This server"}
                        <span className={chosenIp ? "ip-meta mono" : "ip-meta"}>
                          {chosenIp
                            ? `${proxyTypeName(chosenIp.type)} · ${chosenIp.host}:${chosenIp.port}`
                            : "Detected automatically"}
                        </span>
                      </span>
                      <span className="ip-address">
                        <span className="mono">{registerIp ?? "—"}</span>
                        {registerIp && <CopyIcon value={registerIp} label={`Copy ${registerIp}`} />}
                      </span>
                      <span className="ip-status">
                        {chosenIp && (
                          <StatusPill tone={staticIpState(chosenIp).tone}>{staticIpState(chosenIp).label}</StatusPill>
                        )}
                      </span>
                    </div>
                  </div>
                )}
                <div
                  className="ip-list ip-list-choice"
                  role="radiogroup"
                  aria-labelledby="connect-ip-title"
                  hidden={!ipOpen}
                >
                  <IpChoice
                    checked={staticIpId === null}
                    onSelect={() => setStaticIpId(null)}
                    name="This server"
                    meta="Detected automatically"
                    address={serverIp}
                  />
                  {staticIps.map((ip) => {
                    const state = staticIpState(ip);
                    return (
                      <IpChoice
                        key={ip.id}
                        checked={staticIpId === ip.id}
                        onSelect={() => setStaticIpId(ip.id)}
                        name={ip.label}
                        meta={`${proxyTypeName(ip.type)} · ${ip.host}:${ip.port}`}
                        monoMeta
                        address={ip.exit_ip}
                        status={<StatusPill tone={state.tone}>{state.label}</StatusPill>}
                      />
                    );
                  })}
                </div>
                {addingIp && (
                  <StaticIpForm
                    onSaved={(saved) => {
                      onStaticIpSaved(saved);
                      setStaticIpId(saved.id);
                      setAddingIp(false);
                    }}
                    onCancel={() => setAddingIp(false)}
                  />
                )}
                {errors.static_ip_id && <p className="field-error">{errors.static_ip_id}</p>}
                {chosenIp?.last_error && <p className="field-error">{chosenIp.last_error}</p>}
                {registerIp && !codeLogin && (
                  <p className="connect-help">
                    Register <span className="mono">{registerIp}</span> as the static IP in your {broker.name} API app.
                  </p>
                )}
              </section>
            </>
          )}

          {!broker.simulated && (
            <section className="connect-section" aria-labelledby="connect-auto-title">
              <div className="connect-head">
                <h2 id="connect-auto-title" className="connect-title">
                  Automatic login
                </h2>
                <button
                  type="button"
                  role="switch"
                  aria-checked={autoLogin}
                  aria-labelledby="connect-auto-title"
                  className="switch"
                  onClick={() => setAutoLogin(!autoLogin)}
                >
                  <span className="switch-thumb" aria-hidden="true" />
                </button>
              </div>
              <p className="connect-help">
                {autoLogin
                  ? (method?.auto_login_help ?? broker.auto_login_help)
                  : `Volrix logs in to ${broker.name} for you every trading day, before the market opens.`}
              </p>
              {autoLogin && (
                <div className="connect-grid">
                  {autoFields.map(field)}
                  <div className="field">
                    <label htmlFor="auto-login-time">Daily login time (IST)</label>
                    <select
                      id="auto-login-time"
                      value={loginTime}
                      onChange={(event) => setLoginTime(event.target.value)}
                      aria-invalid={errors.auto_login_time ? true : undefined}
                    >
                      {LOGIN_TIMES.map((time) => (
                        <option key={time} value={time}>
                          {time}
                        </option>
                      ))}
                    </select>
                    {errors.auto_login_time && <p className="field-error">{errors.auto_login_time}</p>}
                  </div>
                </div>
              )}
            </section>
          )}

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
