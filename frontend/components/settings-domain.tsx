"use client";

import { useEffect, useState, useSyncExternalStore, type FormEvent } from "react";

import { ApiError, api, toApiError, type DomainCheck, type DomainCheckPart, type DomainSettings } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { useApi } from "@/lib/use-api";

import { CopyIcon } from "./connect-broker";
import { FormAlert } from "./form-alert";
import { TextField } from "./text-field";
import { Button, Card, Notice, Skeleton, StatusPill, type Tone } from "./ui";

const noSubscribe = () => () => {};
const browserHost = () => window.location.host;
const serverHost = () => "";

function overall(check: DomainCheck | null, checking: boolean): { tone: Tone; label: string } {
  if (checking) return { tone: "neutral", label: "Checking…" };
  if (!check) return { tone: "neutral", label: "Not checked" };
  if (check.ready) return { tone: "success", label: "Working" };
  if (!check.caddy.ok) return { tone: "danger", label: "Caddy stopped" };
  if (!check.dns || check.dns.addresses.length === 0) return { tone: "warning", label: "Waiting for DNS" };
  return { tone: "warning", label: "No certificate yet" };
}

function CheckRow({
  label,
  part,
  ok,
  bad,
  waiting,
  checking,
}: {
  label: string;
  part: DomainCheckPart | null | undefined;
  ok: string;
  bad: string;
  waiting: string;
  checking: boolean;
}) {
  const tone = checking || !part ? "wait" : part.ok ? "ok" : part.ok === null ? "wait" : "bad";
  const text = checking ? "Checking…" : !part ? waiting : part.ok ? ok : part.ok === null ? waiting : bad;
  return (
    <li className="domain-check">
      <span className="data-dot" aria-hidden="true" data-tone={tone} />
      <span className="domain-check-label">{label}</span>
      <span className="domain-check-text">
        {text}
        {!checking && part?.error && <span className="field-hint">{part.error}</span>}
      </span>
    </li>
  );
}

function DnsRecord({ name, ip }: { name: string; ip: string | null }) {
  return (
    <div className="domain-dns">
      <span className="settings-row-label">DNS record</span>
      <div className="ip-list">
        <div className="ip-row">
          <span className="ip-name">
            A<span className="ip-meta mono">{name}</span>
          </span>
          <span className="ip-address">
            <span className="mono">{ip ?? "Detecting…"}</span>
            {ip && <CopyIcon value={ip} label={`Copy ${ip}`} />}
          </span>
          <span className="ip-status" />
        </div>
      </div>
      <p className="field-hint">
        Add it where your domain&apos;s DNS is managed, and open ports 80 and 443 on this server&apos;s firewall. Caddy
        gets a free Let&apos;s Encrypt certificate on the first visit.
      </p>
    </div>
  );
}

export function DomainSetup({
  onboarding = false,
  onChange,
}: {
  onboarding?: boolean;
  onChange?: (settings: DomainSettings) => void;
}) {
  const settings = useApi<DomainSettings>("/settings/domain");
  const serverIp = useApi<{ ip: string }>("/network/public-ip");
  const host = useSyncExternalStore(noSubscribe, browserHost, serverHost);
  const [check, setCheck] = useState<DomainCheck | null>(null);
  const [checkRun, setCheckRun] = useState(0);
  const [checking, setChecking] = useState(true);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | undefined>();
  const [failure, setFailure] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [unlinking, setUnlinking] = useState(false);

  const current = settings.data;
  const linked = current?.domain ?? null;
  const ip = check?.server_ip ?? serverIp.data?.ip ?? null;
  const state = overall(check, checking);

  useEffect(() => {
    if (current) onChange?.(current);
  }, [current, onChange]);

  useEffect(() => {
    let active = true;
    api<DomainCheck>("/settings/domain/check", { method: "POST" }).then(
      (result) => {
        if (!active) return;
        setCheck(result);
        setCheckError(null);
        setChecking(false);
      },
      (failed: unknown) => {
        if (!active) return;
        setCheckError(toApiError(failed, "Couldn't run the checks. Try again.").message);
        setChecking(false);
      },
    );
    return () => {
      active = false;
    };
  }, [checkRun]);

  function recheck() {
    setChecking(true);
    setCheckRun((run) => run + 1);
  }

  function saved(next: DomainSettings) {
    settings.setData(next);
    setEditing(false);
    setConfirming(false);
    setValue("");
    setCheck(null);
    recheck();
  }

  async function link(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(undefined);
    setFailure(null);
    if (!value.trim()) {
      setError("Enter a domain, like trade.example.com.");
      return;
    }
    setSaving(true);
    try {
      saved(await api<DomainSettings>("/settings/domain", { method: "PUT", body: { domain: value.trim() } }));
    } catch (failed) {
      const apiError = failed instanceof ApiError ? failed : null;
      if (apiError?.fields.domain) setError(apiError.fields.domain);
      else setFailure(toApiError(failed, "Couldn't link the domain. Try again.").message);
    } finally {
      setSaving(false);
    }
  }

  async function unlink() {
    setFailure(null);
    setUnlinking(true);
    try {
      saved(await api<DomainSettings>("/settings/domain", { method: "DELETE" }));
    } catch (failed) {
      setFailure(toApiError(failed, "Couldn't unlink the domain. Try again.").message);
    } finally {
      setUnlinking(false);
    }
  }

  if (!current) {
    return settings.error ? <Notice tone="danger">{settings.error.message}</Notice> : <Skeleton lines={5} />;
  }

  const caddyDown = !checking && check?.caddy.ok === false;

  const form = (
    <form className="form domain-form" onSubmit={link} noValidate>
      <TextField
        id="domain-name"
        label="Domain or subdomain"
        placeholder={linked ?? "trade.example.com"}
        autoComplete="off"
        autoCapitalize="none"
        spellCheck={false}
        inputMode="url"
        hint="One you control. A subdomain such as trade.example.com leaves your main website alone."
        value={value}
        onChange={(event) => setValue(event.target.value)}
        error={error}
      />
      <div className="form-actions form-actions-start">
        <Button variant="primary" type="submit" busy={saving} busyLabel="Linking…">
          {linked ? "Save domain" : "Link domain"}
        </Button>
        {editing && (
          <Button
            variant="ghost"
            onClick={() => {
              setEditing(false);
              setError(undefined);
            }}
          >
            Cancel
          </Button>
        )}
      </div>
    </form>
  );

  return (
    <div className="domain-setup">
      {failure && <FormAlert>{failure}</FormAlert>}

      {linked && current.url ? (
        <>
          <div className="ip-list">
            <div className="ip-row">
              <span className="ip-name">
                <a className="domain-link" href={current.url} target="_blank" rel="noreferrer">
                  {linked}
                </a>
                {current.linked_at && <span className="ip-meta">Linked {formatDateTime(current.linked_at)}</span>}
              </span>
              <span className="ip-address">
                <CopyIcon value={current.url} label={`Copy ${current.url}`} />
              </span>
              <span className="ip-status">
                <StatusPill tone={state.tone}>{state.label}</StatusPill>
              </span>
            </div>
          </div>

          <ul className="domain-checks" aria-live="polite">
            <CheckRow
              label="Caddy"
              part={check?.caddy}
              ok="Running"
              bad="Not running"
              waiting="Not checked"
              checking={checking}
            />
            <CheckRow
              label="DNS"
              part={check?.dns}
              ok={`Points at this server${ip ? ` (${ip})` : ""}`}
              bad={check?.dns?.addresses.length ? "Points somewhere else" : "Not found"}
              waiting="Couldn't compare"
              checking={checking}
            />
            <CheckRow
              label="HTTPS"
              part={check?.https}
              ok="Certificate valid, app answering"
              bad="Not working yet"
              waiting="Checked once Caddy runs and DNS resolves"
              checking={checking}
            />
          </ul>
          {checkError && <p className="field-error">{checkError}</p>}

          {!checking && check && !check.ready && <DnsRecord name={linked} ip={ip} />}

          {onboarding ? (
            <p className="field-hint">Broker redirect URLs on the next step use this domain.</p>
          ) : (
            <Notice tone="info">
              Broker redirect URLs now start with <span className="mono">{current.url}/connect/</span>. Update them in
              each broker&apos;s API app before its next login.
            </Notice>
          )}
          {check?.ready && host !== linked && (
            <p className="field-hint">
              Open <a href={current.url}>{current.url}</a> and sign in with the same email and password.
            </p>
          )}

          {editing ? (
            form
          ) : confirming ? (
            <div className="domain-confirm" role="group" aria-label="Unlink the domain">
              <p>
                Unlink <strong>{linked}</strong>? Anyone who opens it loses access, and Caddy stops renewing its
                certificate.
              </p>
              <div className="form-actions form-actions-start">
                <Button variant="danger" onClick={unlink} busy={unlinking} busyLabel="Unlinking…">
                  Unlink
                </Button>
                <Button variant="ghost" onClick={() => setConfirming(false)}>
                  Cancel
                </Button>
              </div>
            </div>
          ) : (
            <div className="form-actions form-actions-start">
              <Button onClick={recheck} busy={checking} busyLabel="Checking…">
                Check again
              </Button>
              <Button variant="ghost" onClick={() => setEditing(true)}>
                Change domain
              </Button>
              <Button variant="ghost" onClick={() => setConfirming(true)}>
                Unlink
              </Button>
            </div>
          )}
        </>
      ) : (
        <>
          <DnsRecord name="trade.example.com" ip={ip} />
          {caddyDown && (
            <Notice tone="warning" title="Caddy isn't running">
              {check?.caddy.error} You can link the domain now; it works once Caddy runs.
            </Notice>
          )}
          {form}
        </>
      )}
    </div>
  );
}

export function DomainCard() {
  return (
    <Card
      title="Domain"
      description="Open Volrix Trade from anywhere at your own domain or subdomain, over HTTPS. Caddy runs with the app and serves only the domain linked here."
    >
      <DomainSetup />
    </Card>
  );
}
