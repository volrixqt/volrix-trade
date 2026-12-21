"use client";

import Link from "next/link";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  volrixApi,
  type VolrixAccount,
  type VolrixChatAction,
  type VolrixChatActions,
  type VolrixChatMode,
  type VolrixStrategies,
  type VolrixStrategy,
} from "@/lib/api";
import { formatDate, formatIstMoment } from "@/lib/format";
import { httpsUrl } from "@/lib/safe-url";
import { useApi } from "@/lib/use-api";

import { Button, Notice, Skeleton, StatusPill, type Tone } from "./ui";

function errorText(reason: unknown, fallback: string): string {
  return reason instanceof ApiError ? reason.message : fallback;
}

export function VolrixMark() {
  return <span className="volrix-mark" aria-hidden="true" />;
}

export function useVolrixConnect(returnTo: string) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function connect() {
    setBusy(true);
    setError(null);
    try {
      const { url } = await volrixApi.connect(returnTo);
      const target = httpsUrl(url);
      if (!target) throw new ApiError(0, "Volrix sent an address this app won't open. Try again.");
      window.location.assign(target);
    } catch (reason) {
      setError(errorText(reason, "Couldn't reach Volrix. Try again."));
      setBusy(false);
    }
  }
  return { connect, busy, error };
}

const MARKET_NAMES: Record<string, string> = {
  india_index_fno: "Index F&O",
  india_stock_fno: "Stock F&O",
  india_mcx: "MCX",
  delta_exchange: "Delta Exchange",
  binance_perp: "Binance perpetuals",
};

function strategyMeta(strategy: VolrixStrategy): string {
  const market = strategy.market ? (MARKET_NAMES[strategy.market] ?? strategy.market.replaceAll("_", " ")) : null;
  const parts = [strategy.symbol, market, strategy.folder?.name].filter(Boolean);
  return parts.join(" · ") || "No market set";
}

function StrategyRow({
  account,
  strategy,
  onImported,
}: {
  account: VolrixAccount;
  strategy: VolrixStrategy;
  onImported: (strategy: VolrixStrategy) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function importIt() {
    setBusy(true);
    setError(null);
    try {
      const imported = await volrixApi.import(account.id, strategy.id);
      onImported({ ...strategy, imported });
    } catch (reason) {
      setError(errorText(reason, "Couldn't import this strategy."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="ip-row strategy-row">
      <span className="ip-name">
        {strategy.title || "Untitled strategy"}
        <span className="ip-meta">{strategyMeta(strategy)}</span>
      </span>
      <span className="ip-meta strategy-updated">
        {strategy.updated_at ? `Updated ${formatDate(strategy.updated_at.slice(0, 10))}` : ""}
      </span>
      <span className="ip-action">
        {strategy.imported ? (
          <Link href={`/strategies/${strategy.imported.strategy_id}`} className="button button-ghost button-sm">
            Imported ✓
          </Link>
        ) : (
          <Button size="sm" onClick={importIt} busy={busy} busyLabel="Importing…">
            Import
          </Button>
        )}
      </span>
      {error && <p className="account-row-note text-danger strategy-error">{error}</p>}
    </li>
  );
}

const CHAT_MODES: { value: VolrixChatMode; label: string }[] = [
  { value: "off", label: "Off" },
  { value: "read", label: "Read only" },
  { value: "act", label: "Read and act" },
];

const ACT_WARNING =
  "Volrix chat can then use every tool this instance offers: place, change or cancel real orders, stop, create, change or delete strategies, add, change or delete broker accounts and their credentials, static IPs and stored history, stop market data, change the calendar, market hours, leverage, Telegram and the linked domain, and log broker accounts out or sign out your other sessions. Each change asks for your approval in Volrix chat first.";

const NO_SETUP_LINK = "Open Volrix and go to Settings → Plugins.";

function chatStatus(account: VolrixAccount): { tone: Tone; text: string } {
  const { status, detail } = account.chat;
  switch (status) {
    case "off":
      return { tone: "neutral", text: "Off" };
    case "connecting":
      return { tone: "info", text: "Connecting…" };
    case "setup":
      return { tone: "warning", text: "Connected, finish in Volrix" };
    case "ready":
      return { tone: "success", text: "Connected, Volrix chat can use this instance" };
    case "offline":
      return { tone: "warning", text: detail ? `Offline, retrying (${detail})` : "Offline, retrying" };
    case "reconnect":
      return { tone: "danger", text: "Removed on volrix.ai. Reconnect this account" };
    case "stopped":
      return { tone: "danger", text: detail ?? "Stopped" };
  }
}

function ChatAccess({ account, onChanged }: { account: VolrixAccount; onChanged: (account: VolrixAccount) => void }) {
  const [saving, setSaving] = useState<VolrixChatMode | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const labelId = `volrix-chat-${account.id}`;
  const status = chatStatus(account);
  const halted = account.chat.status === "stopped";

  async function save(mode: VolrixChatMode) {
    setConfirming(false);
    setError(null);
    setSaving(mode);
    try {
      onChanged(await volrixApi.setChat(account.id, mode));
    } catch (reason) {
      setError(errorText(reason, "Couldn't change Volrix chat access."));
    } finally {
      setSaving(null);
    }
  }

  function choose(mode: VolrixChatMode) {
    if (saving) return;
    if (mode === "act" && account.chat.mode !== "act") {
      setConfirming(true);
      return;
    }
    setConfirming(false);
    if (mode !== account.chat.mode || halted) void save(mode);
  }

  return (
    <div className="volrix-chat">
      <div className="settings-row">
        <div className="settings-row-text">
          <span className="settings-row-label" id={labelId}>
            Volrix chat access
          </span>
          <span className="field-hint volrix-chat-status">
            <StatusPill tone={status.tone}>{status.text}</StatusPill>
            {account.chat.status === "setup" &&
              (account.chat.setup_url ? (
                <a href={account.chat.setup_url} target="_blank" rel="noreferrer">
                  Finish in Volrix ↗
                </a>
              ) : (
                <span>{NO_SETUP_LINK}</span>
              ))}
            {halted && <span>Choose a mode again to retry.</span>}
          </span>
        </div>
        <div
          className="settings-theme"
          role="radiogroup"
          aria-labelledby={labelId}
          aria-busy={saving !== null || undefined}
          tabIndex={-1}
        >
          {CHAT_MODES.map(({ value, label }) => (
            <button
              key={value}
              type="button"
              role="radio"
              aria-checked={(saving ?? (confirming ? "act" : account.chat.mode)) === value}
              className="settings-theme-option"
              disabled={saving !== null}
              onClick={() => choose(value)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      {confirming && (
        <Notice tone="warning" title="Let Volrix chat act on this instance?">
          <p>{ACT_WARNING}</p>
          <span className="volrix-chat-confirm">
            <Button size="sm" variant="primary" onClick={() => void save("act")}>
              Allow read and act
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setConfirming(false)}>
              Cancel
            </Button>
          </span>
        </Notice>
      )}
      {!confirming && account.chat.mode === "act" && <p className="field-hint volrix-chat-warning">{ACT_WARNING}</p>}
      {error && <p className="field-error">{error}</p>}
    </div>
  );
}

const OUTCOMES: Record<VolrixChatAction["outcome"], { tone: Tone; label: string }> = {
  ok: { tone: "success", label: "Done" },
  error: { tone: "danger", label: "Failed" },
  refused: { tone: "warning", label: "Refused" },
  invalid: { tone: "neutral", label: "Bad arguments" },
  too_large: { tone: "warning", label: "Too large" },
  timeout: { tone: "warning", label: "Timed out" },
  cancelled: { tone: "warning", label: "Cancelled" },
  busy: { tone: "warning", label: "Busy" },
};

const OTHER_CALLS: Record<string, string> = {
  initialize: "start",
  "notifications/initialized": "ready notice",
  ping: "ping",
  "tools/list": "tool list",
  unsupported: "unsupported",
  invalid: "invalid",
  ignored: "ignored",
  timeout: "timed out",
  cancelled: "cancelled",
  too_large: "too large",
  busy: "busy",
  over_budget: "over the hourly limit",
};

function otherCalls(counts: Record<string, number>): string {
  const parts = Object.entries(counts)
    .filter(([, count]) => count > 0)
    .map(([key, count]) => `${count} ${OTHER_CALLS[key] ?? key}`);
  return parts.length ? `Since Volrix Trade started, also: ${parts.join(", ")}.` : "";
}

function same(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

function keepUnchanged(current: VolrixAccount[], next: VolrixAccount[]): VolrixAccount[] {
  const known = new Map(current.map((account) => [account.id, account]));
  return next.map((account) => {
    const old = known.get(account.id);
    return old && same(old, account) ? old : account;
  });
}

function ChatActions({ version }: { version: number }) {
  const [data, setData] = useState<VolrixChatActions | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    volrixApi.chatActions().then(
      (result) => {
        if (!active) return;
        setData((current) => (current && same(current, result) ? current : result));
        setError(null);
      },
      (reason: unknown) => {
        if (active) setError(errorText(reason, "Couldn't load the actions from Volrix chat."));
      },
    );
    return () => {
      active = false;
    };
  }, [version]);

  return (
    <section className="connect-section volrix-chat-actions" aria-labelledby="volrix-chat-actions">
      <div className="connect-head">
        <h2 id="volrix-chat-actions">Actions from Volrix chat</h2>
        {data && data.total > data.items.length && (
          <span className="field-hint">
            Latest {data.items.length} of {data.total}
          </span>
        )}
      </div>
      {error && <p className="field-error">{error}</p>}
      {data && otherCalls(data.other_calls) && <p className="field-hint">{otherCalls(data.other_calls)}</p>}
      {data && data.items.length === 0 && (
        <p className="connect-help">Volrix chat hasn&apos;t used a tool on this instance yet.</p>
      )}
      {data && data.items.length > 0 && (
        <ul className="ip-list volrix-chat-log">
          {data.items.map((item) => {
            const outcome = OUTCOMES[item.outcome] ?? { tone: "neutral", label: item.outcome };
            return (
              <li key={item.id} className="ip-row volrix-chat-entry">
                <span className="ip-name">
                  {item.tool || item.method || "Invalid call"}
                  <span className="ip-meta">
                    {formatIstMoment(item.at)} · {item.email || "Volrix account"}
                    {item.mode === "read" ? " · read only" : ""}
                  </span>
                  {item.summary && <code className="volrix-chat-args">{item.summary}</code>}
                  {item.detail && <span className="ip-meta">{item.detail}</span>}
                </span>
                <span className="ip-action">
                  <StatusPill tone={outcome.tone}>{outcome.label}</StatusPill>
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

const AccountStrategies = memo(function AccountStrategies({
  account,
  returnTo,
  onRemoved,
  onChanged,
}: {
  account: VolrixAccount;
  returnTo: string;
  onRemoved: () => void;
  onChanged?: (account: VolrixAccount) => void;
}) {
  const [data, setData] = useState<VolrixStrategies | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [needsReconnect, setNeedsReconnect] = useState(account.needs_reconnect);
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [removing, setRemoving] = useState(false);
  const reconnect = useVolrixConnect(returnTo);

  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(search.trim()), 300);
    return () => window.clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    let active = true;
    volrixApi.strategies(account.id, query).then(
      (result) => {
        if (!active) return;
        setData(result);
        setError(null);
        setNeedsReconnect(false);
      },
      (reason: unknown) => {
        if (!active) return;
        setError(errorText(reason, "Couldn't load your strategies."));
        if (reason instanceof ApiError && reason.status === 409) setNeedsReconnect(true);
      },
    );
    return () => {
      active = false;
    };
  }, [account.id, query]);

  async function disconnect() {
    setRemoving(true);
    try {
      await volrixApi.disconnect(account.id);
      onRemoved();
    } catch (reason) {
      setError(errorText(reason, "Couldn't disconnect."));
      setRemoving(false);
    }
  }

  function imported(strategy: VolrixStrategy) {
    setData((current) =>
      current
        ? { ...current, items: current.items.map((item) => (item.id === strategy.id ? strategy : item)) }
        : current,
    );
  }

  const label = account.name ? `${account.name} · ${account.email}` : account.email || account.sub;
  return (
    <section className="connect-section volrix-account" aria-label={`Volrix account ${label}`}>
      <div className="connect-head">
        <h2 className="volrix-account-name">
          <VolrixMark />
          <span>{label}</span>
          {needsReconnect && <StatusPill tone="warning">Reconnect</StatusPill>}
        </h2>
        <span className="volrix-account-actions">
          {needsReconnect && (
            <Button size="sm" variant="primary" onClick={reconnect.connect} busy={reconnect.busy} busyLabel="Opening…">
              Reconnect ↗
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={disconnect} busy={removing} busyLabel="Disconnecting…">
            Disconnect
          </Button>
        </span>
      </div>
      {onChanged && <ChatAccess account={account} onChanged={onChanged} />}
      {(data?.total ?? 0) > 8 || query ? (
        <input
          className="volrix-search"
          type="search"
          placeholder="Search your strategies"
          aria-label="Search your strategies"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
      ) : null}
      {error && <p className="field-error">{reconnect.error ?? error}</p>}
      {!data && !error && <p className="connect-help">Loading your strategies…</p>}
      {data && data.items.length === 0 && (
        <p className="connect-help">
          {query
            ? "No strategy matches."
            : "No saved strategies in this account yet. Save one on volrix.ai, then come back."}
        </p>
      )}
      {data && data.items.length > 0 && (
        <ul className="ip-list ip-list-strategies">
          {data.items.map((strategy) => (
            <StrategyRow key={strategy.id} account={account} strategy={strategy} onImported={imported} />
          ))}
        </ul>
      )}
      {data && data.total > data.items.length && (
        <p className="connect-help">
          Showing {data.items.length} of {data.total}. Search to find the rest.
        </p>
      )}
    </section>
  );
});

export function VolrixAccounts({
  accounts,
  returnTo,
  onChanged,
  onAccount,
}: {
  accounts: VolrixAccount[];
  returnTo: string;
  onChanged: () => void;
  onAccount?: (account: VolrixAccount) => void;
}) {
  return (
    <>
      {accounts.map((account) => (
        <AccountStrategies
          key={account.id}
          account={account}
          returnTo={returnTo}
          onRemoved={onChanged}
          onChanged={onAccount}
        />
      ))}
    </>
  );
}

const SETTLING = new Set(["connecting", "setup", "offline"]);

export function VolrixCard({ returnTo = "/settings?tab=volrix-accounts" }: { returnTo?: string }) {
  const accounts = useApi<VolrixAccount[]>("/volrix/accounts");
  const connect = useVolrixConnect(returnTo);
  const [logVersion, setLogVersion] = useState(0);
  const list = useMemo(() => accounts.data ?? [], [accounts.data]);
  const empty = !accounts.loading && accounts.data && list.length === 0;
  const chatOn = list.some((account) => account.chat.mode !== "off");
  const settling = list.some((account) => account.chat.mode !== "off" && SETTLING.has(account.chat.status));
  const { setData } = accounts;
  const latest = useRef(list);

  useEffect(() => {
    latest.current = list;
  }, [list]);

  useEffect(() => {
    if (!chatOn) return;
    let busy = false;
    const timer = window.setInterval(
      () => {
        if (busy || document.visibilityState === "hidden") return;
        busy = true;
        volrixApi
          .accounts()
          .then(
            (next) => {
              if (!same(latest.current, next)) setData(keepUnchanged(latest.current, next));
            },
            () => undefined,
          )
          .finally(() => {
            busy = false;
          });
        setLogVersion((value) => value + 1);
      },
      settling ? 4000 : 15000,
    );
    return () => window.clearInterval(timer);
  }, [chatOn, settling, setData]);

  const changed = useCallback(
    (updated: VolrixAccount) => {
      setData(latest.current.map((account) => (account.id === updated.id ? updated : account)));
      setLogVersion((value) => value + 1);
    },
    [setData],
  );
  return (
    <section className="volrix-settings">
      <header className="volrix-settings-head">
        <span className="volrix-logo" aria-hidden="true" />
        <p className="volrix-settings-lede">
          Import your saved strategies from volrix.ai, and choose whether Volrix chat may read or act on this instance.
        </p>
        {list.length > 0 && (
          <Button size="sm" onClick={connect.connect} busy={connect.busy} busyLabel="Opening…">
            + Add account
          </Button>
        )}
      </header>
      {accounts.error && <Notice tone="danger">{accounts.error.message}</Notice>}
      {connect.error && <Notice tone="danger">{connect.error}</Notice>}
      {accounts.loading && !accounts.data && <Skeleton lines={3} />}
      {empty && (
        <div className="volrix-empty">
          <span className="volrix-logo volrix-logo-large" aria-hidden="true" />
          <p className="cell-title">No account connected</p>
          <Button variant="primary" onClick={connect.connect} busy={connect.busy} busyLabel="Opening Volrix…">
            Connect Volrix ↗
          </Button>
        </div>
      )}
      {list.length > 0 && (
        <div className="volrix-card">
          <VolrixAccounts accounts={list} returnTo={returnTo} onChanged={accounts.reload} onAccount={changed} />
        </div>
      )}
      {list.length > 0 && <ChatActions version={logVersion} />}
    </section>
  );
}
