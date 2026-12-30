"use client";

import { useEffect, useRef, useState, type DragEvent, type FormEvent, type ReactNode } from "react";

import {
  ApiError,
  volrixApi,
  type StrategyDraft,
  type VolrixAccount,
  type VolrixStrategy,
} from "@/lib/api";
import { formatDate } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { useVolrixStrategies } from "@/lib/use-volrix-strategies";

import { InfoTip, Segmented } from "./compact-ui";
import { CodeIcon, FileIcon, LinkIcon, SearchIcon, UserIcon } from "./icons";
import { timeframeLabel } from "./strategy-list";
import { matches as matchesText, PickerPanel, type PickGroup, type PickOption } from "./ticker-pickers";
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
const ROWS = 50;
const NO_FOLDER = "none";
const EVERY = "all";
const SHORT_LIST = 8;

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

function LoadError({
  message,
  action = "Retry",
  onRetry,
}: {
  message: string;
  action?: string;
  onRetry: () => void;
}) {
  return (
    <p className="field-error" role="alert">
      {message}{" "}
      <button type="button" className="link-button" onClick={onRetry}>
        {action}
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

function accountLabel(account: VolrixAccount): string {
  return account.name ? `${account.name} · ${account.email}` : account.email;
}

function folderKey({ account, strategy }: AccountRow): string {
  return strategy.folder ? `${account.id}:${strategy.folder.id}` : NO_FOLDER;
}

function matches({ strategy }: AccountRow, words: string[]): boolean {
  const text = [strategy.title, strategy.symbol, strategy.folder?.name, strategy.description].join(" ").toLowerCase();
  return words.every((word) => text.includes(word));
}

type AccountRow = { account: VolrixAccount; strategy: VolrixStrategy };

type Folder = { key: string; account: VolrixAccount; name: string; count: number };

function foldersOf(rows: AccountRow[]): Folder[] {
  const found = new Map<string, Folder>();
  for (const row of rows) {
    if (!row.strategy.folder) continue;
    const key = folderKey(row);
    const count = (found.get(key)?.count ?? 0) + 1;
    found.set(key, { key, account: row.account, name: row.strategy.folder.name, count });
  }
  return [...found.values()].sort((a, b) => a.name.localeCompare(b.name));
}

function pickGroups(text: string, top: PickOption[], sections: PickGroup[]): PickGroup[] {
  return [{ title: "", options: top }, ...sections].map((group) => ({
    ...group,
    options: group.options.filter((option) => matchesText(`${option.name} ${group.title}`, text)),
  }));
}

function AccountStrategyRow({
  strategy,
  account,
  accountName,
  fetching,
  onFetching,
  onDraft,
}: {
  strategy: VolrixStrategy;
  account: VolrixAccount;
  accountName: string | null;
  fetching: string | null;
  onFetching: (id: string | null) => void;
  onDraft: (draft: StrategyDraft) => void;
}) {
  const onScreen = useOnScreen();
  const [error, setError] = useState<string | null>(null);
  const id = `${account.id}:${strategy.id}`;
  async function use() {
    onFetching(id);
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
    accountName,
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
        busy={fetching === id}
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
  const { lists, retry } = useVolrixStrategies(list);
  const [pickedAccount, setPickedAccount] = useState<number | null>(null);
  const [pickedFolder, setPickedFolder] = useState("");
  const [search, setSearch] = useState("");
  const [shown, setShown] = useState(ROWS);
  const [fetching, setFetching] = useState<string | null>(null);

  if (accounts.loading && !accounts.data) return <Skeleton lines={3} />;
  if (accounts.error) return <LoadError message={accounts.error.message} onRetry={accounts.reload} />;
  if (list.length === 0) {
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

  const several = list.length > 1;
  const account = several ? list.find((item) => item.id === pickedAccount) : list[0];
  const scope = account ? [account] : list;
  const loading = scope.some((item) => lists[item.id]?.loading ?? true);
  const failed = scope.filter((item) => lists[item.id]?.error);
  const all: AccountRow[] = scope.flatMap((item) =>
    (lists[item.id]?.items ?? []).map((strategy) => ({ account: item, strategy })),
  );
  if (scope.length > 1) {
    all.sort((a, b) => (b.strategy.updated_at ?? "").localeCompare(a.strategy.updated_at ?? ""));
  }

  const folders = foldersOf(all);
  const unfiled = all.filter((row) => !row.strategy.folder).length;
  const folder = pickedFolder && all.some((row) => folderKey(row) === pickedFolder) ? pickedFolder : "";

  const words = search.toLowerCase().split(/\s+/).filter(Boolean);
  const found = all.filter((row) => (!folder || folderKey(row) === folder) && matches(row, words));
  const rows = found.slice(0, shown);
  const filtered = folder !== "" || words.length > 0;

  function accountGroups(text: string): PickGroup[] {
    const options = list.map((item) => ({
      id: String(item.id),
      name: item.name || item.email,
      detail: item.name ? item.email : undefined,
      selected: item.id === account?.id,
    }));
    return pickGroups(text, [{ id: EVERY, name: "All accounts", selected: !account }], [{ title: "Accounts", options }]);
  }

  function folderGroups(text: string): PickGroup[] {
    const top: PickOption[] = [{ id: EVERY, name: "All folders", detail: String(all.length), selected: folder === "" }];
    if (unfiled > 0) {
      top.push({ id: NO_FOLDER, name: "No folder", detail: String(unfiled), selected: folder === NO_FOLDER });
    }
    const sections = scope.map((item) => ({
      title: scope.length > 1 ? accountLabel(item) : "Folders",
      options: folders
        .filter((found) => found.account.id === item.id)
        .map(({ key, name, count }) => ({ id: key, name, detail: String(count), selected: key === folder })),
    }));
    return pickGroups(text, top, sections);
  }

  function clear() {
    setSearch("");
    setPickedFolder("");
    setShown(ROWS);
  }

  return (
    <div className="import-panel">
      <div className="import-account-bar">
        {several ? (
          <PickerPanel
            name="Volrix account"
            className="import-pick"
            label={account ? account.name || account.email : "All accounts"}
            placeholder="Search accounts"
            searchable={list.length > SHORT_LIST}
            empty="No account matches."
            groups={accountGroups}
            onPick={(id) => {
              setPickedAccount(id === EVERY ? null : Number(id));
              setPickedFolder("");
              setShown(ROWS);
            }}
          />
        ) : (
          <span className="import-account-name">
            <VolrixMark />
            {accountLabel(list[0])}
          </span>
        )}
        {folders.length > 0 && (
          <PickerPanel
            name="Folder"
            className="import-pick"
            label={
              folder === NO_FOLDER ? "No folder" : (folders.find((item) => item.key === folder)?.name ?? "All folders")
            }
            placeholder="Search folders"
            searchable={folders.length > SHORT_LIST}
            empty="No folder matches."
            groups={folderGroups}
            onPick={(id) => {
              setPickedFolder(id === EVERY ? "" : id);
              setShown(ROWS);
            }}
          />
        )}
        <label className="strat-search import-search">
          <SearchIcon size={14} />
          <input
            type="search"
            placeholder="Search name, symbol or folder"
            aria-label="Search your strategies"
            autoComplete="off"
            spellCheck={false}
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
              setShown(ROWS);
            }}
          />
        </label>
      </div>
      {failed.map((item) => {
        const error = lists[item.id].error;
        const who = several ? `${accountLabel(item)}: ` : "";
        // 409 is the backend saying the account's sign-in has ended.
        return error?.status === 409 ? (
          <LoadError
            key={item.id}
            message={`${who}${error.message}`}
            action={connect.busy ? "Opening Volrix…" : "Reconnect ↗"}
            onRetry={connect.connect}
          />
        ) : (
          <LoadError key={item.id} message={`${who}${error?.message}`} onRetry={() => retry(item.id)} />
        );
      })}
      {connect.error && <p className="field-error">{connect.error}</p>}
      {rows.length > 0 && (
        <ul className="import-list" aria-label="Your Volrix strategies">
          {rows.map((row) => (
            <AccountStrategyRow
              key={`${row.account.id}:${row.strategy.id}`}
              strategy={row.strategy}
              account={row.account}
              accountName={scope.length > 1 ? row.account.email || row.account.name : null}
              fetching={fetching}
              onFetching={setFetching}
              onDraft={onDraft}
            />
          ))}
        </ul>
      )}
      {all.length === 0 && loading && <Skeleton lines={3} />}
      {all.length === 0 && !loading && failed.length === 0 && (
        <p className="import-count">
          No saved strategies in {scope.length > 1 ? "these accounts" : "this account"} yet. Save one on volrix.ai first.
        </p>
      )}
      {all.length > 0 && (
        <div className="import-foot">
          <p className="import-count" role="status">
            {found.length === 0
              ? loading
                ? "No match yet. Still loading…"
                : "No strategy matches."
              : `Showing ${rows.length} of ${found.length}${loading ? ". Loading the rest…" : ""}`}
            {found.length === 0 && filtered && !loading && (
              <>
                {" "}
                <button type="button" className="link-button" onClick={clear}>
                  Clear filters
                </button>
              </>
            )}
          </p>
          {found.length > rows.length && (
            <Button size="sm" onClick={() => setShown((value) => value + ROWS)}>
              Load more
            </Button>
          )}
        </div>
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
