"use client";

import { useEffect, useState, useSyncExternalStore, type FormEvent } from "react";

import {
  ApiError,
  api,
  toApiError,
  type ApiTokenRow,
  type ApiTokenScope,
  type DomainSettings,
  type NewApiToken,
  type TwoFactorStatus,
} from "@/lib/api";
import { formatAgo, formatDate } from "@/lib/format";
import { useApi } from "@/lib/use-api";

import { CopyBlock, CopyField } from "./copy-field";
import { CodeField } from "./settings-security";
import { TextField } from "./text-field";
import { Button, Card, EmptyState, Notice, PageHeader, Skeleton, StatusPill } from "./ui";

type McpTool = {
  name: string;
  title?: string;
  description: string;
  annotations?: { readOnlyHint?: boolean; destructiveHint?: boolean };
};

type ToolGroup = { key: "read" | "change" | "orders"; label: string; note: string; tools: McpTool[] };

function groupTools(tools: McpTool[]): ToolGroup[] {
  const groups: ToolGroup[] = [
    { key: "read", label: "Read", note: "Look only; nothing changes.", tools: [] },
    { key: "change", label: "Change", note: "Strategies, accounts, calendar and settings.", tools: [] },
    { key: "orders", label: "Orders, stops and deletions", note: "Ask the assistant to confirm with you first.", tools: [] },
  ];
  for (const tool of tools) {
    const group = tool.annotations?.destructiveHint ? 2 : tool.annotations?.readOnlyHint ? 0 : 1;
    groups[group].tools.push(tool);
  }
  return groups.filter((group) => group.tools.length > 0);
}

function useMcpTools() {
  const [tools, setTools] = useState<McpTool[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    async function load(): Promise<McpTool[]> {
      const found: McpTool[] = [];
      let cursor: string | undefined;
      for (let page = 0; page < 20; page += 1) {
        const reply = await api<{ result?: { tools: McpTool[]; nextCursor?: string } }>("/mcp", {
          body: { jsonrpc: "2.0", id: page + 1, method: "tools/list", params: cursor ? { cursor } : {} },
        });
        found.push(...(reply.result?.tools ?? []));
        cursor = reply.result?.nextCursor;
        if (!cursor) break;
      }
      return found;
    }
    load().then(
      (list) => active && setTools(list),
      (reason: unknown) => active && setError(toApiError(reason, "Couldn't load the tool list.").message),
    );
    return () => {
      active = false;
    };
  }, []);
  return { tools, error };
}

function remoteArgs(url: string): string[] {
  return url.startsWith("http://") ? ["-y", "mcp-remote", url, "--allow-http"] : ["-y", "mcp-remote", url];
}

function signInConfig(url: string): string {
  return JSON.stringify({ mcpServers: { "volrix-trade": { command: "npx", args: remoteArgs(url) } } }, null, 2);
}

function keyConfig(url: string, key: string): string {
  return JSON.stringify(
    {
      mcpServers: {
        "volrix-trade": {
          command: "npx",
          args: [...remoteArgs(url), "--header", "Authorization:${VOLRIX_AUTH}"],
          env: { VOLRIX_AUTH: `Bearer ${key}` },
        },
      },
    },
    null,
    2,
  );
}

const noSubscribe = () => () => {};
const browserOrigin = () => window.location.origin;
const serverOrigin = () => "";

function ToolList() {
  const { tools, error } = useMcpTools();
  return (
    <div className="mcp-tools">
      {error && <Notice tone="danger">{error}</Notice>}
      {!tools && !error && <Skeleton lines={4} />}
      {tools &&
        groupTools(tools).map((group) => (
          <section key={group.key} className="mcp-tool-group" aria-label={group.label}>
            <header>
              <strong>{group.label}</strong>
              <span className="muted">
                {group.tools.length} tools · {group.note}
              </span>
            </header>
            <ul>
              {group.tools.map((tool) => (
                <li key={tool.name} title={tool.description}>
                  <code>{tool.name}</code>
                  <span className="muted">{tool.title}</span>
                </li>
              ))}
            </ul>
          </section>
        ))}
    </div>
  );
}

function KeySnippets({ url, token }: { url: string; token: NewApiToken }) {
  const header = `Authorization: Bearer ${token.token}`;
  const remote = remoteArgs(url).slice(1).join(" ");
  return (
    <div className="mcp-snippets">
      <div className="mcp-step">
        <span className="mcp-step-label">Claude Code</span>
        <CopyField
          value={`claude mcp add --transport http volrix-trade ${url} --header "${header}"`}
          label="Claude Code command with the key"
        />
      </div>
      <div className="mcp-step">
        <span className="mcp-step-label">Claude Desktop</span>
        <CopyBlock value={keyConfig(url, token.token)} label="Claude Desktop config with the key" />
      </div>
      <div className="mcp-step">
        <span className="mcp-step-label">Other clients</span>
        <CopyField value={`npx ${remote} --header "${header}"`} label="mcp-remote command with the key" />
        <CopyField value={header} label="Authorization header" />
      </div>
    </div>
  );
}

function ConnectCard({
  needsCode,
  onKeyCreated,
}: {
  needsCode: boolean;
  onKeyCreated: (token: NewApiToken) => void;
}) {
  const browser = useSyncExternalStore(noSubscribe, browserOrigin, serverOrigin);
  const domain = useApi<DomainSettings>("/settings/domain");
  const [creating, setCreating] = useState(false);
  const [key, setKey] = useState<NewApiToken | null>(null);
  const origin = domain.data?.url ?? (domain.loading ? "" : browser);
  const url = origin ? `${origin}/api/mcp` : "";
  const plainHttp = url.startsWith("http://");

  function created(token: NewApiToken) {
    setKey(token);
    setCreating(false);
    onKeyCreated(token);
  }

  return (
    <Card title="Connect an assistant">
      <div className="mcp-connect">
        <section className="mcp-option" aria-labelledby="mcp-sign-in">
          <h3 id="mcp-sign-in">Sign in with the URL</h3>
          <p className="muted mcp-hint">Paste it into your assistant, then approve it here.</p>
          {url ? <CopyField value={url} label="MCP server URL" /> : <Skeleton lines={1} />}
          {domain.data && !domain.data.url && plainHttp && (
            <p className="muted mcp-hint">claude.ai and ChatGPT need HTTPS: link a domain in Settings → Domain.</p>
          )}
          {url && (
            <details className="mcp-config">
              <summary>Claude Code and Claude Desktop</summary>
              <div className="mcp-snippets">
                <div className="mcp-step">
                  <span className="mcp-step-label">Claude Code</span>
                  <CopyField
                    value={`claude mcp add --transport http volrix-trade ${url}`}
                    label="Claude Code command"
                  />
                </div>
                <div className="mcp-step">
                  <span className="mcp-step-label">Claude Desktop</span>
                  <CopyBlock value={signInConfig(url)} label="Claude Desktop config" />
                </div>
              </div>
            </details>
          )}
        </section>
        <section className="mcp-option" aria-labelledby="mcp-key">
          <h3 id="mcp-key">Or use a key</h3>
          <p className="muted mcp-hint">For clients that can&apos;t sign in, and for scripts.</p>
          {creating && (
            <NewTokenForm
              needsCode={needsCode}
              defaultName="AI assistant"
              submitLabel="Create key"
              onCreated={created}
              onCancel={() => setCreating(false)}
            />
          )}
          {!creating && !key && (
            <div className="token-form">
              <Button variant="primary" onClick={() => setCreating(true)}>
                Create a key
              </Button>
            </div>
          )}
          {key && (
            <>
              <Notice tone="warning" title="Copy it now: the key is shown only once">
                <Button size="sm" variant="ghost" onClick={() => setKey(null)}>
                  Done
                </Button>
              </Notice>
              {url && <KeySnippets url={url} token={key} />}
            </>
          )}
        </section>
      </div>
      <ToolList />
    </Card>
  );
}

type Errors = Record<string, string>;

const EXPIRY_CHOICES = [
  { days: 30, label: "30 days" },
  { days: 90, label: "90 days" },
  { days: 365, label: "1 year" },
  { days: 0, label: "Never" },
];

const SCOPE_CHOICES: { value: ApiTokenScope; label: string; hint: string }[] = [
  { value: "read", label: "Read only", hint: "Looks at everything you can see. Can't place orders or change anything." },
  { value: "full", label: "Full access", hint: "Does everything you can here, including live orders." },
];

function fieldsOf(reason: unknown): Errors | null {
  return reason instanceof ApiError && Object.keys(reason.fields).length > 0 ? reason.fields : null;
}

function Confirmation({
  id,
  needsCode,
  password,
  code,
  errors,
  onPassword,
  onCode,
}: {
  id: string;
  needsCode: boolean;
  password: string;
  code: string;
  errors: Errors;
  onPassword: (value: string) => void;
  onCode: (value: string) => void;
}) {
  return (
    <>
      <TextField
        id={`${id}-password`}
        label="Your password"
        type="password"
        autoComplete="current-password"
        value={password}
        onChange={(event) => onPassword(event.target.value)}
        error={errors.password}
      />
      {needsCode && <CodeField id={`${id}-code`} value={code} onChange={onCode} error={errors.code} allowRecovery />}
    </>
  );
}

function NewTokenForm({
  needsCode,
  defaultName = "",
  submitLabel = "Create token",
  onCreated,
  onCancel,
}: {
  needsCode: boolean;
  defaultName?: string;
  submitLabel?: string;
  onCreated: (token: NewApiToken) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState(defaultName);
  const [scope, setScope] = useState<ApiTokenScope>("read");
  const [days, setDays] = useState(90);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<Errors>({});
  const [failure, setFailure] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setFailure(null);
    const local: Errors = {};
    if (!name.trim()) local.name = "Name the token, for example the script or assistant that uses it.";
    if (!password) local.password = "Enter your password.";
    if (needsCode && !code.trim()) local.code = "Enter a code from your app or a recovery code.";
    setErrors(local);
    if (Object.keys(local).length > 0) return;
    setBusy(true);
    try {
      const body = { name, scope, expires_in_days: days || null, password, code: needsCode ? code : null };
      onCreated(await api<NewApiToken>("/tokens", { body }));
    } catch (reason) {
      const fields = fieldsOf(reason);
      if (fields) setErrors(fields);
      else setFailure(toApiError(reason, "Couldn't create the token.").message);
      setCode("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="form token-new" onSubmit={submit} noValidate>
      <TextField
        id="token-name"
        label="Name"
        placeholder="For example Claude Desktop or my-rebalance-script"
        maxLength={80}
        autoFocus
        value={name}
        onChange={(event) => setName(event.target.value)}
        error={errors.name}
      />
      <fieldset className="token-scope">
        <legend>Access</legend>
        {SCOPE_CHOICES.map((choice) => (
          <label key={choice.value} className="token-scope-choice">
            <input
              type="radio"
              name="token-scope"
              value={choice.value}
              checked={scope === choice.value}
              onChange={() => setScope(choice.value)}
            />
            <span>
              {choice.label}
              <small>{choice.hint}</small>
            </span>
          </label>
        ))}
      </fieldset>
      <div className="field">
        <label htmlFor="token-expiry">Stops working after</label>
        <select id="token-expiry" value={days} onChange={(event) => setDays(Number(event.target.value))}>
          {EXPIRY_CHOICES.map((choice) => (
            <option key={choice.days} value={choice.days}>
              {choice.label}
            </option>
          ))}
        </select>
      </div>
      <Confirmation
        id="token-new"
        needsCode={needsCode}
        password={password}
        code={code}
        errors={errors}
        onPassword={setPassword}
        onCode={setCode}
      />
      {failure && <Notice tone="danger">{failure}</Notice>}
      <div className="form-actions form-actions-start">
        <Button variant="ghost" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
        <Button type="submit" variant="primary" busy={busy} busyLabel="Creating…">
          {submitLabel}
        </Button>
      </div>
    </form>
  );
}

function expiryText(token: ApiTokenRow): string {
  if (!token.expires_at) return "no expiry";
  const day = formatDate(token.expires_at.slice(0, 10));
  return token.expired ? `expired ${day}` : `expires ${day}`;
}

function TokenRow({
  token,
  needsCode,
  onRevoked,
}: {
  token: ApiTokenRow;
  needsCode: boolean;
  onRevoked: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<Errors>({});
  const [failure, setFailure] = useState<string | null>(null);

  async function revoke(event: FormEvent) {
    event.preventDefault();
    setFailure(null);
    const local: Errors = {};
    if (!password) local.password = "Enter your password.";
    if (needsCode && !code.trim()) local.code = "Enter a code from your app or a recovery code.";
    setErrors(local);
    if (Object.keys(local).length > 0) return;
    setBusy(true);
    try {
      await api(`/tokens/${token.id}/revoke`, { body: { password, code: needsCode ? code : null } });
      onRevoked();
    } catch (reason) {
      const fields = fieldsOf(reason);
      if (fields) setErrors(fields);
      else setFailure(toApiError(reason, "Couldn't revoke the token.").message);
      setCode("");
      setBusy(false);
    }
  }

  return (
    <li className="token-row">
      <span className="token-name">
        <span>
          {token.name}{" "}
          <StatusPill tone={token.expired ? "neutral" : token.scope === "full" ? "warning" : "success"}>
            {token.expired ? "Expired" : token.scope === "full" ? "Full access" : "Read only"}
          </StatusPill>
        </span>
        <span className="muted">
          <code>{token.prefix}…</code> · created {formatDate(token.created_at.slice(0, 10))} · {expiryText(token)} ·{" "}
          {token.last_used_at ? `last used ${formatAgo(token.last_used_at)}` : "never used"}
        </span>
      </span>
      {!confirming && (
        <span className="token-actions">
          <Button size="sm" variant="ghost" onClick={() => setConfirming(true)}>
            Revoke
          </Button>
        </span>
      )}
      {confirming && (
        <form className="form token-revoke" onSubmit={revoke} noValidate>
          <Confirmation
            id={`token-revoke-${token.id}`}
            needsCode={needsCode}
            password={password}
            code={code}
            errors={errors}
            onPassword={setPassword}
            onCode={setCode}
          />
          {failure && <Notice tone="danger">{failure}</Notice>}
          <div className="form-actions form-actions-start">
            <Button size="sm" variant="ghost" onClick={() => setConfirming(false)} disabled={busy}>
              Keep
            </Button>
            <Button size="sm" variant="danger" type="submit" busy={busy} busyLabel="Revoking…">
              Revoke now
            </Button>
          </div>
        </form>
      )}
    </li>
  );
}

type TokensState = ReturnType<typeof useApi<ApiTokenRow[]>>;

function TokensCard({ tokens, needsCode }: { tokens: TokensState; needsCode: boolean }) {
  const [adding, setAdding] = useState(false);
  const [created, setCreated] = useState<NewApiToken | null>(null);
  const active = (tokens.data ?? []).filter((token) => !token.expired).length;

  function onCreated(token: NewApiToken) {
    setCreated(token);
    setAdding(false);
    tokens.setData([...(tokens.data ?? []), token]);
  }

  return (
    <Card
      title="API tokens"
      description="One per script or assistant, so you can revoke each alone. Read only looks; full access can place orders."
      actions={tokens.data && <StatusPill tone="neutral">{active} active</StatusPill>}
    >
      {adding ? (
        <NewTokenForm needsCode={needsCode} onCreated={onCreated} onCancel={() => setAdding(false)} />
      ) : (
        <div className="token-form">
          <Button variant="primary" onClick={() => setAdding(true)}>
            New token
          </Button>
        </div>
      )}
      {created && (
        <Notice tone="warning" title={`Copy “${created.name}” now`}>
          <p>This is the only time it&apos;s shown. Store it in your client&apos;s secret settings.</p>
          <CopyField value={created.token} label="New API token" />
          <Button size="sm" variant="ghost" onClick={() => setCreated(null)}>
            I&apos;ve copied it
          </Button>
        </Notice>
      )}
      {tokens.error && <Notice tone="danger">{tokens.error.message}</Notice>}
      {!tokens.data && !tokens.error && <Skeleton lines={2} />}
      {tokens.data && tokens.data.length === 0 && (
        <EmptyState title="No tokens yet">Create one for each script or assistant that needs access.</EmptyState>
      )}
      {tokens.data && tokens.data.length > 0 && (
        <ul className="token-list">
          {tokens.data.map((token) => (
            <TokenRow
              key={token.id}
              token={token}
              needsCode={needsCode}
              onRevoked={() => {
                tokens.setData((tokens.data ?? []).filter((row) => row.id !== token.id));
                if (created?.id === token.id) setCreated(null);
              }}
            />
          ))}
        </ul>
      )}
    </Card>
  );
}

export function McpPage() {
  const tokens = useApi<ApiTokenRow[]>("/tokens");
  const twoFactor = useApi<TwoFactorStatus>("/auth/2fa");
  const needsCode = twoFactor.data?.enabled ?? false;
  return (
    <div className="general-page mcp-page">
      <PageHeader
        title="API & MCP"
        description="Use this workspace from AI assistants (MCP) and scripts (REST API)."
      />
      <ConnectCard
        needsCode={needsCode}
        onKeyCreated={(token) => tokens.setData([...(tokens.data ?? []), token])}
      />
      <TokensCard tokens={tokens} needsCode={needsCode} />
    </div>
  );
}
