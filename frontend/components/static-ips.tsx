"use client";

import { useState, type KeyboardEvent } from "react";

import { ApiError, api, type ProxyType, type StaticIp, type StaticIpBrief } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { CopyField } from "./copy-field";
import { FormAlert } from "./form-alert";
import { SortHeader } from "./sortable";
import { TextField } from "./text-field";
import { Button, Card, Notice, StatusPill, type Tone } from "./ui";

export const PROXY_TYPES: { value: ProxyType; label: string }[] = [
  { value: "http", label: "HTTP" },
  { value: "https", label: "HTTPS" },
  { value: "socks5", label: "SOCKS5" },
];

type ProxyLogin = "password" | "token";

const PROXY_LOGINS: { value: ProxyLogin; label: string }[] = [
  { value: "password", label: "User ID and password" },
  { value: "token", label: "Access token" },
];

export function proxyTypeName(type: ProxyType): string {
  return PROXY_TYPES.find((item) => item.value === type)?.label ?? type;
}

export function staticIpState(ip: StaticIpBrief): { tone: Tone; label: string } {
  if (ip.last_error) return { tone: "danger", label: "Not working" };
  if (ip.exit_ip && ip.last_checked_at) return { tone: "success", label: "Working" };
  return { tone: "neutral", label: "Not checked" };
}

export function lastCheck(ip: StaticIpBrief): string {
  if (!ip.last_checked_at) return "Never checked";
  const latency = ip.last_latency_ms !== null ? ` · ${ip.last_latency_ms} ms` : "";
  return `Checked ${formatDateTime(ip.last_checked_at)}${latency}`;
}

export function joinNames(names: string[]): string {
  if (names.length <= 1) return names.join("");
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

type Errors = Record<string, string | undefined>;

export function StaticIpForm({
  staticIp,
  onSaved,
  onCancel,
}: {
  staticIp?: StaticIp;
  onSaved: (saved: StaticIp) => void;
  onCancel: () => void;
}) {
  const prefix = staticIp ? `static-ip-${staticIp.id}` : "static-ip-new";
  const [label, setLabel] = useState(staticIp?.label ?? "");
  const [type, setType] = useState<ProxyType>(staticIp?.type ?? "http");
  const [host, setHost] = useState(staticIp?.host ?? "");
  const [port, setPort] = useState(staticIp ? String(staticIp.port) : "");
  const [username, setUsername] = useState(staticIp?.username ?? "");
  const [password, setPassword] = useState("");
  const [chosenLogin, setChosenLogin] = useState<ProxyLogin>(staticIp?.token_set ? "token" : "password");
  const [token, setToken] = useState("");
  const [errors, setErrors] = useState<Errors>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const takesToken = type !== "socks5";
  const login = takesToken ? chosenLogin : "password";

  async function save() {
    setFailure(null);
    const found: Errors = {};
    if (!label.trim()) found.label = "Enter a name for this static IP.";
    if (!host.trim()) found.host = "Enter the proxy's host name or IP address.";
    if (!/^\d+$/.test(port.trim())) found.port = "Enter a port from 1 to 65535.";
    if (login === "token" && !token.trim() && !staticIp?.token_set) found.token = "Enter the proxy's access token.";
    setErrors(found);
    if (Object.values(found).some(Boolean)) return;
    const body: Record<string, string> = { label, type, host, port: port.trim() };
    if (login === "token") {
      body.username = "";
      if (token.trim()) body.token = token;
    } else {
      body.username = username;
      body.token = "";
      if (password) body.password = password;
    }
    setSaving(true);
    try {
      const saved = staticIp
        ? await api<StaticIp>(`/static-ips/${staticIp.id}`, { method: "PATCH", body })
        : await api<StaticIp>("/static-ips", { body });
      setPassword("");
      setToken("");
      onSaved(saved);
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      setErrors(apiError?.fields ?? {});
      setFailure(apiError?.message ?? "Couldn't save the static IP. Try again.");
    } finally {
      setSaving(false);
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Enter" && event.target instanceof HTMLInputElement) {
      event.preventDefault();
      if (!saving) void save();
    }
  }

  return (
    <div className="nested-fields static-ip-form" onKeyDown={onKeyDown}>
      {failure && <FormAlert>{failure}</FormAlert>}
      <TextField
        id={`${prefix}-label`}
        label="Name"
        hint="For example “Office line” or “Home fibre”."
        autoComplete="off"
        value={label}
        onChange={(event) => setLabel(event.target.value)}
        error={errors.label}
      />
      <div className="field">
        <span className="field-label" id={`${prefix}-type-label`}>
          Type
        </span>
        <div className="choice-grid choice-grid-compact" role="radiogroup" aria-labelledby={`${prefix}-type-label`}>
          {PROXY_TYPES.map((item) => (
            <button
              key={item.value}
              type="button"
              role="radio"
              aria-checked={type === item.value}
              className="choice"
              onClick={() => setType(item.value)}
            >
              {item.label}
            </button>
          ))}
        </div>
        {errors.type && <p className="field-error">{errors.type}</p>}
      </div>
      <div className="field-pair static-ip-address">
        <TextField
          id={`${prefix}-host`}
          label="Host"
          placeholder="proxy.example.com"
          autoComplete="off"
          spellCheck={false}
          value={host}
          onChange={(event) => setHost(event.target.value)}
          error={errors.host}
        />
        <TextField
          id={`${prefix}-port`}
          label="Port"
          placeholder="3128"
          inputMode="numeric"
          autoComplete="off"
          value={port}
          onChange={(event) => setPort(event.target.value)}
          error={errors.port}
        />
      </div>
      {takesToken && (
        <div className="field">
          <span className="field-label" id={`${prefix}-login-label`}>
            Login
          </span>
          <div className="choice-grid" role="radiogroup" aria-labelledby={`${prefix}-login-label`}>
            {PROXY_LOGINS.map((item) => (
              <button
                key={item.value}
                type="button"
                role="radio"
                aria-checked={login === item.value}
                className="choice"
                onClick={() => setChosenLogin(item.value)}
              >
                {item.label}
              </button>
            ))}
          </div>
        </div>
      )}
      {login === "token" ? (
        <TextField
          id={`${prefix}-token`}
          label="Access token"
          hint="Your proxy provider may call it an API key. Volrix sends it as “Proxy-Authorization: Bearer”."
          type="password"
          autoComplete="off"
          spellCheck={false}
          placeholder={staticIp?.token_set ? "Saved · enter a new value to replace it" : undefined}
          value={token}
          onChange={(event) => setToken(event.target.value)}
          error={errors.token}
        />
      ) : (
        <div className="field-pair">
          <TextField
            id={`${prefix}-username`}
            label="User ID"
            hint="Leave empty if the proxy doesn't ask for one."
            autoComplete="off"
            spellCheck={false}
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            error={errors.username}
          />
          <TextField
            id={`${prefix}-password`}
            label="Password"
            type="password"
            autoComplete="new-password"
            placeholder={staticIp?.password_set ? "Saved · enter a new value to replace it" : undefined}
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            error={errors.password}
          />
        </div>
      )}
      <p className="field-hint">
        When you add a static IP or change how to reach it, Volrix checks it: it asks an IP echo service through the
        proxy and shows the IP brokers will see.
      </p>
      <div className="button-row">
        <Button variant="primary" size="sm" onClick={save} busy={saving} busyLabel="Saving…">
          {staticIp ? "Save" : "Save and check"}
        </Button>
        <Button variant="ghost" size="sm" onClick={onCancel} disabled={saving}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

function StaticIpRow({
  ip,
  onEdit,
  onChanged,
  onDeleted,
  onFailure,
}: {
  ip: StaticIp;
  onEdit: () => void;
  onChanged: (saved: StaticIp) => void;
  onDeleted: () => void;
  onFailure: (message: string) => void;
}) {
  const [busy, setBusy] = useState<"check" | "delete" | null>(null);
  const [confirming, setConfirming] = useState(false);
  const state = staticIpState(ip);

  async function check() {
    setBusy("check");
    try {
      onChanged(await api<StaticIp>(`/static-ips/${ip.id}/check`, { method: "POST" }));
    } catch (error) {
      onFailure(error instanceof ApiError ? error.message : "Couldn't check the static IP.");
    } finally {
      setBusy(null);
    }
  }

  async function remove() {
    setBusy("delete");
    try {
      await api(`/static-ips/${ip.id}`, { method: "DELETE" });
      onDeleted();
    } catch (error) {
      onFailure(error instanceof ApiError ? error.message : "Couldn't delete the static IP.");
      setConfirming(false);
    } finally {
      setBusy(null);
    }
  }

  return (
    <tr role="row">
      <td className="conn-ip-name" role="cell">
        <span className="cell-title">{ip.label}</span>
        <span className="cell-meta mono">
          {proxyTypeName(ip.type)} · {ip.host}:{ip.port}
        </span>
      </td>
      <td className="conn-ip-address" role="cell">
        <span className="conn-mobile-label" aria-hidden="true">
          Exit IP
        </span>
        <span className="mono">{ip.exit_ip ?? <span className="muted">—</span>}</span>
      </td>
      <td className="conn-ip-status" role="cell">
        <StatusPill tone={state.tone}>{state.label}</StatusPill>
        <span className="cell-meta">{lastCheck(ip)}</span>
        {ip.last_error && <span className="cell-meta text-danger">{ip.last_error}</span>}
      </td>
      <td className="conn-ip-accounts" role="cell">
        <span className="conn-mobile-label" aria-hidden="true">
          Used by
        </span>
        {ip.accounts.length > 0 ? (
          <span className="cell-meta-strong">{joinNames(ip.accounts.map((account) => account.label))}</span>
        ) : (
          <span className="muted">Not used</span>
        )}
      </td>
      <td className="num conn-ip-actions" role="cell">
        {confirming ? (
          <span className="row-actions">
            <Button size="sm" variant="ghost" onClick={() => setConfirming(false)} disabled={busy !== null}>
              Keep
            </Button>
            <Button size="sm" variant="danger" onClick={remove} busy={busy === "delete"}>
              Delete
            </Button>
          </span>
        ) : (
          <span className="row-actions">
            <Button size="sm" variant="ghost" onClick={check} busy={busy === "check"} busyLabel="Checking…">
              Check
            </Button>
            <Button size="sm" variant="ghost" onClick={onEdit} disabled={busy !== null}>
              Edit
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setConfirming(true)} disabled={busy !== null}>
              Delete
            </Button>
          </span>
        )}
      </td>
    </tr>
  );
}

const STATE_ORDER: Record<string, number> = { Working: 0, "Not checked": 1, "Not working": 2 };

const IP_COLUMNS: SortColumns<StaticIp> = {
  label: (ip) => ip.label,
  exit: (ip) => ip.exit_ip,
  status: (ip) => STATE_ORDER[staticIpState(ip).label],
  accounts: (ip) => (ip.accounts.length > 0 ? joinNames(ip.accounts.map((account) => account.label)) : null),
};

export function StaticIps() {
  const list = useApi<StaticIp[]>("/static-ips");
  const serverIp = useApi<{ ip: string | null }>("/network/public-ip");
  const [editing, setEditing] = useState<number | "new" | null>(null);
  const [message, setMessage] = useState<{ tone: "success" | "danger"; text: string } | null>(null);
  const table = useSort("static-ips", IP_COLUMNS);
  const rows = list.data ?? [];
  const current = typeof editing === "number" ? rows.find((row) => row.id === editing) : undefined;

  function replace(saved: StaticIp) {
    const known = rows.some((row) => row.id === saved.id);
    list.setData(known ? rows.map((row) => (row.id === saved.id ? saved : row)) : [...rows, saved]);
  }

  function result(saved: StaticIp) {
    replace(saved);
    setMessage(
      saved.last_error
        ? { tone: "danger", text: saved.last_error }
        : { tone: "success", text: `“${saved.label}” works. Brokers see ${saved.exit_ip}.` },
    );
  }

  return (
    <Card
      title="Static IP"
      description="Brokers only accept API orders from an IP you register with them. Register this server's IP, or send an account's calls through a static IP proxy."
      actions={
        editing === null && (
          <Button
            onClick={() => {
              setMessage(null);
              setEditing("new");
            }}
          >
            Add proxy
          </Button>
        )
      }
    >
      <div className="conn-server-ip">
        <span className="conn-server-ip-label">This server</span>
        {serverIp.data?.ip ? (
          <CopyField value={serverIp.data.ip} label="This server's public IP" />
        ) : (
          <span className="muted">{serverIp.loading ? "Finding the IP…" : "Couldn't detect the IP"}</span>
        )}
        <span className="conn-server-ip-note">
          Used by every account without a proxy. Streams, instrument lists and the calendar always use it.
        </span>
      </div>
      {list.error && <Notice tone="danger">{list.error.message}</Notice>}
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
      {(editing === "new" || current) && (
        <StaticIpForm
          key={editing}
          staticIp={current}
          onSaved={(saved) => {
            setEditing(null);
            result(saved);
          }}
          onCancel={() => setEditing(null)}
        />
      )}

      {rows.length > 0 && (
        <div className="table-scroll conn-responsive-table conn-ip-table">
          <table className="data-table" role="table">
            <thead role="rowgroup">
              <tr>
                <SortHeader table={table} column="label">Static IP</SortHeader>
                <SortHeader table={table} column="exit">Exit IP</SortHeader>
                <SortHeader table={table} column="status">Status</SortHeader>
                <SortHeader table={table} column="accounts">Used by</SortHeader>
                <th scope="col" className="num">
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {table.apply(rows).map((ip) => (
                <StaticIpRow
                  key={ip.id}
                  ip={ip}
                  onEdit={() => {
                    setMessage(null);
                    setEditing(ip.id);
                  }}
                  onChanged={result}
                  onDeleted={() => {
                    list.setData(rows.filter((row) => row.id !== ip.id));
                    setMessage({ tone: "success", text: `Deleted “${ip.label}”.` });
                  }}
                  onFailure={(text) => setMessage({ tone: "danger", text })}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
