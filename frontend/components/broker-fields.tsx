"use client";

import { useState, type ReactNode } from "react";

import type { Broker, LoginMethod, StaticIp } from "@/lib/api";

import { InfoTip } from "./compact-ui";
import { CopyField, CopyIcon } from "./copy-field";
import { LoginMethodPicker } from "./login-method";
import { joinNames, StaticIpForm } from "./static-ips";
import { FieldLabel } from "./text-field";

const LOGIN_TIMES = Array.from({ length: 19 }, (_, index) => {
  const minutes = 7 * 60 + 30 + index * 5;
  return `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
});

const ADD_IP = "add";

export function AppSection({
  broker,
  method,
  onMethod,
  children,
}: {
  broker: Broker;
  method: LoginMethod | undefined;
  onMethod: (id: string) => void;
  children: ReactNode;
}) {
  const redirectLogin = method?.redirect_login ?? broker.redirect_login;
  const codeLogin = method?.code_login ?? false;
  return (
    <section className="connect-section" aria-labelledby="connect-app-title">
      <div className="connect-head">
        <h3 id="connect-app-title" className="connect-title">
          {redirectLogin ? "API app" : "Login"}
        </h3>
        {!codeLogin && (
          <a href={broker.console_url} target="_blank" rel="noreferrer" className="connect-link">
            Developer console ↗
          </a>
        )}
      </div>
      <LoginMethodPicker broker={broker} method={method} onChange={onMethod} />
      <div className="connect-grid">{children}</div>
      {redirectLogin && (
        <div className="field">
          <span className="field-label">
            Redirect URL for your {broker.name} app
            <InfoTip label="About the redirect URL">{broker.redirect_help}</InfoTip>
          </span>
          <CopyField value={broker.redirect_url} label="Redirect URL" />
        </div>
      )}
      <details className="connect-how">
        <summary>{codeLogin ? "How this login works" : "Where do I find these?"}</summary>
        <p className="connect-help">{method?.console_help ?? broker.console_help}</p>
      </details>
    </section>
  );
}

export function NameAndIpSection({
  name,
  brokerName,
  registers,
  staticIps,
  serverIp,
  value,
  onChange,
  onAdded,
  accountId,
  error,
}: {
  name: ReactNode;
  brokerName: string;
  /** Whether the broker has an API app where the IP has to be registered. */
  registers: boolean;
  staticIps: StaticIp[];
  serverIp: string | null;
  value: number | null;
  onChange: (id: number | null) => void;
  onAdded: (ip: StaticIp) => void;
  accountId?: number;
  error?: string;
}) {
  const [adding, setAdding] = useState(false);
  const chosen = staticIps.find((ip) => ip.id === value);
  const address = chosen ? chosen.exit_ip : serverIp;
  const sharedWith = chosen?.accounts.filter((item) => item.id !== accountId) ?? [];
  const problem = error ?? chosen?.last_error;

  return (
    <section className="connect-section">
      <div className="connect-grid">
        {name}
        <div className="field">
          <FieldLabel
            htmlFor="static-ip"
            label="Static IP"
            tip={`${brokerName} sees this account's calls coming from this IP, and brokers only accept API orders from a registered one.`}
          />
          <select
            id="static-ip"
            value={adding ? ADD_IP : (value ?? "")}
            onChange={(event) => {
              const next = event.target.value;
              setAdding(next === ADD_IP);
              if (next !== ADD_IP) onChange(next ? Number(next) : null);
            }}
            aria-invalid={error ? true : undefined}
            aria-describedby={problem ? "static-ip-error" : undefined}
          >
            <option value="">This server{serverIp ? ` · ${serverIp}` : ""}</option>
            {staticIps.map((ip) => (
              <option key={ip.id} value={ip.id}>
                {ip.label} · {ip.last_error ? "not working" : (ip.exit_ip ?? "not checked")}
              </option>
            ))}
            {value !== null && !chosen && <option value={value}>Current static IP</option>}
            <option value={ADD_IP}>+ Add a static IP…</option>
          </select>
          {problem && (
            <p id="static-ip-error" className="field-error">
              {problem}
            </p>
          )}
        </div>
      </div>
      {adding ? (
        <StaticIpForm
          onSaved={(saved) => {
            onAdded(saved);
            onChange(saved.id);
            setAdding(false);
          }}
          onCancel={() => setAdding(false)}
        />
      ) : (
        address &&
        registers && (
          <p className="connect-help connect-register">
            Register <span className="mono">{address}</span>
            <CopyIcon value={address} label={`Copy ${address}`} /> in your {brokerName} API app.
          </p>
        )
      )}
      {sharedWith.length > 0 && (
        <p className="connect-help">
          Also used by {joinNames(sharedWith.map((item) => `“${item.label}”`))}. Only family accounts may share an IP.
          <InfoTip label="About sharing a static IP">
            Exchanges count you, your spouse, and dependent children or parents as a family.
          </InfoTip>
        </p>
      )}
    </section>
  );
}

export function AutoLoginSection({
  help,
  checked,
  onChange,
  time,
  onTime,
  timeError,
  note,
  children,
}: {
  help: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
  time: string;
  onTime: (time: string) => void;
  timeError?: string;
  note?: string;
  children: ReactNode;
}) {
  const times = LOGIN_TIMES.includes(time) ? LOGIN_TIMES : [time, ...LOGIN_TIMES];
  return (
    <section className="connect-section" aria-labelledby="connect-auto-title">
      <div className="connect-head">
        <span className="connect-title-tip">
          <h3 id="connect-auto-title" className="connect-title">
            Automatic login
          </h3>
          <InfoTip label="About automatic login">{help}</InfoTip>
        </span>
        <button
          type="button"
          role="switch"
          aria-checked={checked}
          aria-labelledby="connect-auto-title"
          className="switch"
          onClick={() => onChange(!checked)}
        >
          <span className="switch-thumb" aria-hidden="true" />
        </button>
      </div>
      {checked && (
        <div className="connect-grid">
          {children}
          <div className="field">
            <FieldLabel
              htmlFor="auto-login-time"
              label="Login time (IST)"
              tip="Every trading day in the market calendar. Weekends and holidays are skipped."
            />
            <select
              id="auto-login-time"
              value={time}
              onChange={(event) => onTime(event.target.value)}
              aria-invalid={timeError ? true : undefined}
              aria-describedby={timeError ? "auto-login-time-error" : undefined}
            >
              {times.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
            {timeError && (
              <p id="auto-login-time-error" className="field-error">
                {timeError}
              </p>
            )}
          </div>
        </div>
      )}
      {note && <p className="connect-help">{note}</p>}
    </section>
  );
}
