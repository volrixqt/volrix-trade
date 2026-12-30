"use client";

import { useEffect, useRef, useState, type DragEvent, type FormEvent, type ReactNode } from "react";

import {
  ApiError,
  volrixApi,
  type StrategyDraft,
  type VolrixAccount,
  type VolrixStrategies,
  type VolrixStrategy,
} from "@/lib/api";
import { formatDate } from "@/lib/format";
import { useApi } from "@/lib/use-api";

import { InfoTip, Segmented } from "./compact-ui";
import { CodeIcon, FileIcon, LinkIcon, SearchIcon, UserIcon } from "./icons";
import { timeframeLabel } from "./strategy-list";
import { Button, Skeleton } from "./ui";
import { useVolrixConnect, VolrixMark } from "./volrix-accounts";

type Source = "paste" | "file" | "account" | "link";

const SOURCES: { value: Source; title: string; help: string; icon: ReactNode }[] = [
  { value: "paste", title: "Paste code", help: "Write or paste the class", icon: <CodeIcon size={14} /> },
  { value: "file", title: "Volrix file", help: "A .json export from volrix.ai", icon: <FileIcon size={14} /> },
  { value: "account", title: "Volrix account", help: "Your saved strategies", icon: <UserIcon size={14} /> },
  { value: "link", title: "Shared link", help: "A volrix.ai shared strategy", icon: <LinkIcon size={14} /> },
];

const MAX_FILE_BYTES = 4 * 1024 * 1024;
const RETURN_TO = "/strategies/new";

function errorText(reason: unknown, fallback: string): string {
  return reason instanceof ApiError ? reason.message : fallback;
}

/** False once the user has left this source, so a slow import can't replace what they are doing now. */
function useOnScreen() {
  const onScreen = useRef(false);
  useEffect(() => {
    onScreen.current = true;
    return () => {
      onScreen.current = false;
    };
  }, []);
  return onScreen;
}

function LoadError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <p className="field-error" role="alert">
      {message}{" "}
      <button type="button" className="link-button" onClick={onRetry}>
        Retry
      </button>
    </p>
  );
}

function draftMeta(draft: StrategyDraft): string {
  const parts = [
    draft.params?.symbol ?? draft.symbol,
    draft.market_name,
    draft.timeframe ? timeframeLabel(draft.timeframe) : null,
    draft.intraday === null ? null : draft.intraday ? "intraday" : "positional",
  ];
  return parts.filter(Boolean).join(" · ") || "No market set";
}

function DraftList({ drafts, onPick }: { drafts: StrategyDraft[]; onPick: (draft: StrategyDraft) => void }) {
  return (
    <ul className="import-list" aria-label="Strategies in the file">
      {drafts.map((draft, index) => (
        <li key={`${draft.title}-${index}`} className="import-row" data-blocked={draft.problem ? true : undefined}>
          <span className="import-row-text">
            <span className="import-row-title">{draft.title}</span>
            <span className="import-row-meta">{draft.problem ?? draftMeta(draft)}</span>
          </span>
          <Button size="sm" onClick={() => onPick(draft)} disabled={Boolean(draft.problem)}>
            Use
          </Button>
        </li>
      ))}
    </ul>
  );
}

function FileSource({ onDraft }: { onDraft: (draft: StrategyDraft) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const onScreen = useOnScreen();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [over, setOver] = useState(false);
  const [file, setFile] = useState<{ name: string; drafts: StrategyDraft[] } | null>(null);

  async function read(picked: File | undefined) {
    if (!picked) return;
    setError(null);
    setFile(null);
    if (picked.size > MAX_FILE_BYTES) {
      setError("This file is larger than 4 MB, more than a Volrix export holds.");
      return;
    }
    setBusy(true);
    try {
      const { drafts } = await volrixApi.draftFromFile(await picked.text());
      if (!onScreen.current) return;
      const usable = drafts.filter((draft) => !draft.problem);
      if (drafts.length === 1 && usable.length === 1) onDraft(usable[0]);
      else if (drafts.length === 1) setError(drafts[0].problem);
      else setFile({ name: picked.name, drafts });
    } catch (reason) {
      setError(errorText(reason, "Couldn't read this file."));
    } finally {
      setBusy(false);
      if (input.current) input.current.value = "";
    }
  }

  function drop(event: DragEvent<HTMLLabelElement>) {
    event.preventDefault();
    setOver(false);
    void read(event.dataTransfer.files[0]);
  }

  return (
    <div className="import-panel">
      <label
        className="import-drop"
        data-over={over || undefined}
        onDragOver={(event) => {
          event.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={drop}
      >
        <input
          ref={input}
          type="file"
          accept=".json,application/json"
          className="visually-hidden"
          onChange={(event) => void read(event.target.files?.[0])}
        />
        <span className="import-drop-icon" aria-hidden="true">
          {busy ? <span className="spinner" /> : "↥"}
        </span>
        <span className="import-drop-text">
          <strong>{busy ? "Reading the file…" : "Drop a Volrix .json export, or choose a file"}</strong>
          <span>From Strategies → Download on volrix.ai · up to 4 MB</span>
        </span>
      </label>
      {error && <p className="field-error">{error}</p>}
      {file && (
        <>
          <p className="import-count">
            {file.name} has {file.drafts.length} strategies. Pick one.
          </p>
          <DraftList drafts={file.drafts} onPick={onDraft} />
        </>
      )}
    </div>
  );
}

function AccountStrategyRow({
  strategy,
  account,
  fetching,
  onFetching,
  onDraft,
}: {
  strategy: VolrixStrategy;
  account: VolrixAccount;
  fetching: string | null;
  onFetching: (id: string | null) => void;
  onDraft: (draft: StrategyDraft) => void;
}) {
  const onScreen = useOnScreen();
  const [error, setError] = useState<string | null>(null);
  async function use() {
    onFetching(strategy.id);
    setError(null);
    try {
      const { drafts } = await volrixApi.draftFromAccount(account.id, strategy.id);
      if (!onScreen.current) return;
      if (drafts[0]?.problem) setError(drafts[0].problem);
      else if (drafts[0]) onDraft(drafts[0]);
    } catch (reason) {
      setError(errorText(reason, "Couldn't fetch this strategy."));
    } finally {
      onFetching(null);
    }
  }
  const meta = [
    strategy.symbol,
    strategy.folder?.name,
    strategy.updated_at ? `updated ${formatDate(strategy.updated_at.slice(0, 10))}` : null,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <li className="import-row">
      <span className="import-row-text">
        <span className="import-row-title">{strategy.title || "Untitled strategy"}</span>
        <span className={error ? "import-row-meta text-danger" : "import-row-meta"}>
          {error ?? (meta || "No market set")}
        </span>
      </span>
      <Button
        size="sm"
        onClick={() => void use()}
        busy={fetching === strategy.id}
        busyLabel="Fetching…"
        disabled={fetching !== null}
      >
        Use
      </Button>
    </li>
  );
}

function AccountSource({ onDraft }: { onDraft: (draft: StrategyDraft) => void }) {
  const accounts = useApi<VolrixAccount[]>("/volrix/accounts");
  const connect = useVolrixConnect(RETURN_TO);
  const list = accounts.data ?? [];
  const [picked, setPicked] = useState<number | null>(null);
  const account = list.find((item) => item.id === picked) ?? list[0];
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [data, setData] = useState<{ key: string; result: VolrixStrategies | null; error: string | null } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [fetching, setFetching] = useState<string | null>(null);
  const key = account ? `${account.id}:${query}:${attempt}` : null;

  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(search.trim()), 300);
    return () => window.clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    if (!account || key === null) return;
    let active = true;
    volrixApi.strategies(account.id, query).then(
      (result) => active && setData({ key, result, error: null }),
      (reason: unknown) =>
        active && setData({ key, result: null, error: errorText(reason, "Couldn't load your strategies.") }),
    );
    return () => {
      active = false;
    };
  }, [account, key, query]);

  if (accounts.loading && !accounts.data) return <Skeleton lines={3} />;
  if (accounts.error) return <LoadError message={accounts.error.message} onRetry={accounts.reload} />;
  if (!account) {
    return (
      <div className="import-panel import-connect">
        <VolrixMark />
        <span className="import-drop-text">
          <strong>No Volrix account connected</strong>
          <span>Connect one to pick a saved strategy (read only).</span>
        </span>
        <Button onClick={connect.connect} busy={connect.busy} busyLabel="Opening Volrix…">
          Connect Volrix ↗
        </Button>
        {connect.error && <p className="field-error">{connect.error}</p>}
      </div>
    );
  }

  const current = data && data.key === key ? data : null;
  const items = current?.result?.items ?? [];
  return (
    <div className="import-panel">
      <div className="import-account-bar">
        {list.length > 1 ? (
          <select
            aria-label="Volrix account"
            value={account.id}
            onChange={(event) => setPicked(Number(event.target.value))}
          >
            {list.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name ? `${item.name} · ${item.email}` : item.email}
              </option>
            ))}
          </select>
        ) : (
          <span className="import-account-name">
            <VolrixMark />
            {account.name ? `${account.name} · ${account.email}` : account.email}
          </span>
        )}
        <label className="strat-search import-search">
          <SearchIcon size={14} />
          <input
            type="search"
            placeholder="Search your strategies"
            aria-label="Search your strategies"
            autoComplete="off"
            spellCheck={false}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </label>
      </div>
      {account.needs_reconnect && (
        <p className="field-error">
          Volrix asks you to connect this account again.{" "}
          <button type="button" className="link-button" onClick={connect.connect}>
            Reconnect ↗
          </button>
        </p>
      )}
      {current?.error && <LoadError message={current.error} onRetry={() => setAttempt((value) => value + 1)} />}
      {!current && <Skeleton lines={3} />}
      {current?.result && items.length === 0 && (
        <p className="import-count">
          {query ? "No strategy matches." : "No saved strategies in this account yet. Save one on volrix.ai first."}
        </p>
      )}
      {items.length > 0 && (
        <ul className="import-list">
          {items.map((strategy) => (
            <AccountStrategyRow
              key={strategy.id}
              strategy={strategy}
              account={account}
              fetching={fetching}
              onFetching={setFetching}
              onDraft={onDraft}
            />
          ))}
        </ul>
      )}
      {current?.result && current.result.total > items.length && (
        <p className="import-count">
          Showing {items.length} of {current.result.total}. Search to find the rest.
        </p>
      )}
    </div>
  );
}

function LinkSource({ onDraft }: { onDraft: (draft: StrategyDraft) => void }) {
  const onScreen = useOnScreen();
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!url.trim()) {
      setError("Paste the link first.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const { drafts } = await volrixApi.draftFromLink(url.trim());
      if (!onScreen.current) return;
      if (drafts[0]?.problem) setError(drafts[0].problem);
      else if (drafts[0]) onDraft(drafts[0]);
    } catch (reason) {
      setError(errorText(reason, "Couldn't open this link."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="import-panel" onSubmit={(event) => void submit(event)} noValidate>
      <div className="import-link-row">
        <input
          type="url"
          inputMode="url"
          aria-label="Shared strategy link"
          placeholder="https://app.volrix.ai/shared-strategy/…"
          spellCheck={false}
          autoComplete="off"
          value={url}
          aria-invalid={error ? true : undefined}
          onChange={(event) => {
            setUrl(event.target.value);
            setError(null);
          }}
        />
        <Button type="submit" variant="primary" size="sm" busy={busy} busyLabel="Opening…">
          Import
        </Button>
        <InfoTip label="About shared links">Works when the author shared the code. Only the link is sent to Volrix.</InfoTip>
      </div>
      {error && (
        <p className="field-error" role="alert">
          {error}
        </p>
      )}
    </form>
  );
}

export function StrategyImport({
  imported,
  onDraft,
  onReset,
}: {
  imported: StrategyDraft | null;
  onDraft: (draft: StrategyDraft) => void;
  onReset: () => void;
}) {
  const [source, setSource] = useState<Source>("paste");

  if (imported) {
    return (
      <section className="import-sources import-done" aria-label="Imported strategy">
        <span className="import-done-check" aria-hidden="true">
          ✓
        </span>
        <span className="import-done-text">
          <strong>{imported.title}</strong>
          <span>
            from {imported.source.kind === "account" ? `Volrix account ${imported.source.label}` : imported.source.label} ·
            nothing is saved until you create it
          </span>
        </span>
        {imported.notes.length > 0 && (
          <InfoTip label="Import notes">
            <ul className="import-notes">
              {imported.notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          </InfoTip>
        )}
        <Button size="sm" variant="ghost" onClick={onReset}>
          Start over
        </Button>
      </section>
    );
  }

  return (
    <section className="import-sources" aria-label="Start from">
      <div className="import-bar">
        <span className="import-title" id="import-title">
          Start from
        </span>
        <Segmented
          label="Start from"
          value={source}
          onChange={setSource}
          options={SOURCES.map((item) => ({
            value: item.value,
            hint: item.help,
            label: (
              <>
                {item.icon}
                {item.title}
              </>
            ),
          }))}
        />
      </div>
      {source === "file" && <FileSource onDraft={onDraft} />}
      {source === "account" && <AccountSource onDraft={onDraft} />}
      {source === "link" && <LinkSource onDraft={onDraft} />}
    </section>
  );
}
