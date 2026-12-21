"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import {
  api,
  toApiError,
  type Account,
  type ApiError,
  type UnreadCount,
  type Update,
  type UpdateLevel,
  type UpdatePage,
} from "@/lib/api";
import { formatAgo, formatIstFull } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { usePolling } from "@/lib/use-polling";

import { Button, EmptyState, Notice, PageHeader, Skeleton, Switch } from "./ui";
import { notifyUpdatesRead } from "./updates-bell";

const LIMIT = 50;
const POLL_MS = 15_000;

export const LEVELS: { value: UpdateLevel; label: string }[] = [
  { value: "info", label: "Info" },
  { value: "warning", label: "Warning" },
  { value: "error", label: "Error" },
  { value: "critical", label: "Critical" },
];

const CATEGORIES: { value: string; label: string }[] = [
  { value: "login", label: "Login" },
  { value: "orders", label: "Orders" },
  { value: "instruments", label: "Instruments" },
  { value: "streams", label: "Data streaming" },
  { value: "calendar", label: "Calendar" },
  { value: "network", label: "Static IPs" },
  { value: "system", label: "System" },
];

function categoryLabel(value: string): string {
  return CATEGORIES.find((item) => item.value === value)?.label ?? value.charAt(0).toUpperCase() + value.slice(1);
}

function LevelBadge({ level }: { level: UpdateLevel }) {
  return (
    <span className={`level-badge level-${level}`}>{LEVELS.find((item) => item.value === level)?.label ?? level}</span>
  );
}

type ListState = { query: string; items: Update[]; nextBefore: number | null; error?: ApiError };

function mergeFirstPage(current: ListState, query: string, page: UpdatePage): ListState {
  if (current.query !== query || page.items.length === 0) {
    return { query, items: page.items, nextBefore: page.next_before };
  }
  const fresh = new Set(page.items.map((item) => item.id));
  const oldest = page.items[page.items.length - 1].id;
  const older =
    page.next_before === null ? [] : current.items.filter((item) => item.id < oldest && !fresh.has(item.id));
  const gap = older.length > 0 && page.items.length >= LIMIT && !current.items.some((item) => fresh.has(item.id));
  if (gap || older.length === 0) return { query, items: page.items, nextBefore: page.next_before };
  return { query, items: [...page.items, ...older], nextBefore: current.nextBefore };
}

function useUpdateList(query: string) {
  const [state, setState] = useState<ListState>({ query: "", items: [], nextBefore: null });
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let active = true;
    api<UpdatePage>(`/updates?${query}`).then(
      (page) => active && setState((current) => mergeFirstPage(current, query, page)),
      (error: unknown) =>
        active &&
        setState((current) =>
          current.query === query
            ? { ...current, error: toApiError(error) }
            : { query, items: [], nextBefore: null, error: toApiError(error) },
        ),
    );
    return () => {
      active = false;
    };
  }, [query, version]);

  const reload = useCallback(() => setVersion((value) => value + 1), []);
  const current = state.query === query;
  return { state: current ? state : null, setState, reload };
}

export function UpdatesPage() {
  const accounts = useApi<Account[]>("/accounts");
  const unread = useApi<UnreadCount>("/updates/unread-count");
  const [levels, setLevels] = useState<UpdateLevel[]>([]);
  const [category, setCategory] = useState("");
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [accountId, setAccountId] = useState("");
  const [loadingMore, setLoadingMore] = useState(false);
  const [markingAll, setMarkingAll] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const params = new URLSearchParams({ limit: String(LIMIT) });
  if (levels.length) params.set("level", levels.join(","));
  if (category) params.set("category", category);
  if (unreadOnly) params.set("unread", "true");
  if (accountId) params.set("account_id", accountId);
  const query = params.toString();
  const list = useUpdateList(query);
  const { setState } = list;

  usePolling(() => {
    list.reload();
    unread.reload();
  }, POLL_MS);

  function toggleLevel(level: UpdateLevel) {
    setLevels((current) =>
      current.includes(level)
        ? current.filter((item) => item !== level)
        : LEVELS.map((item) => item.value).filter((value) => value === level || current.includes(value)),
    );
  }

  function markLocally(ids: number[] | "all") {
    const now = new Date().toISOString();
    setState((current) => ({
      ...current,
      items: current.items.map((item) =>
        !item.read_at && (ids === "all" || ids.includes(item.id)) ? { ...item, read_at: now } : item,
      ),
    }));
  }

  async function markRead(ids: number[]) {
    setFailure(null);
    markLocally(ids);
    try {
      await api<{ updated: number; unread: number }>("/updates/read", { body: { ids } });
      notifyUpdatesRead();
    } catch (error) {
      setFailure(toApiError(error).message);
    } finally {
      unread.reload();
    }
  }

  async function markAllRead() {
    setFailure(null);
    setMarkingAll(true);
    try {
      await api<{ updated: number; unread: number }>("/updates/read", { body: { all: true } });
      markLocally("all");
      notifyUpdatesRead();
      if (unreadOnly) list.reload();
    } catch (error) {
      setFailure(toApiError(error).message);
    } finally {
      setMarkingAll(false);
      unread.reload();
    }
  }

  async function loadMore() {
    const before = list.state?.nextBefore;
    if (before === null || before === undefined) return;
    setLoadingMore(true);
    setFailure(null);
    try {
      const page = await api<UpdatePage>(`/updates?${query}&before=${before}`);
      setState((current) => {
        if (current.query !== query) return current;
        const known = new Set(current.items.map((item) => item.id));
        return {
          ...current,
          items: [...current.items, ...page.items.filter((item) => !known.has(item.id))],
          nextBefore: page.next_before,
        };
      });
    } catch (error) {
      setFailure(toApiError(error).message);
    } finally {
      setLoadingMore(false);
    }
  }

  const state = list.state;
  const unreadCount = unread.data?.count ?? 0;
  const filtered = levels.length > 0 || category !== "" || unreadOnly || accountId !== "";

  return (
    <div className="general-page updates-page">
      <PageHeader
        title="Updates"
        description="What Volrix noticed: logins, orders, instrument refreshes and system events, newest first."
        actions={
          <div className="update-header-actions">
            {unread.data && <span className="update-unread-count">{unreadCount} unread</span>}
            <Button onClick={markAllRead} busy={markingAll} disabled={unreadCount === 0}>
              Mark all read
            </Button>
          </div>
        }
      />

      <div className="search-bar update-filters" role="search" aria-label="Filter updates">
        <div className="field">
          <span className="field-label" id="update-levels-label">
            Level
          </span>
          <div className="filter-chips" role="group" aria-labelledby="update-levels-label">
            {LEVELS.map((item) => (
              <button
                key={item.value}
                type="button"
                className={`filter-chip filter-chip-${item.value}`}
                aria-pressed={levels.includes(item.value)}
                onClick={() => toggleLevel(item.value)}
              >
                {item.label}
              </button>
            ))}
          </div>
        </div>
        <div className="field">
          <label htmlFor="update-category">Category</label>
          <select id="update-category" value={category} onChange={(event) => setCategory(event.target.value)}>
            <option value="">All categories</option>
            {CATEGORIES.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="update-account">Account</label>
          <select id="update-account" value={accountId} onChange={(event) => setAccountId(event.target.value)}>
            <option value="">All accounts</option>
            {accounts.data?.map((account) => (
              <option key={account.id} value={account.id}>
                {account.label} ({account.broker_name})
              </option>
            ))}
          </select>
        </div>
        <div className="update-unread-filter">
          <Switch id="update-unread" checked={unreadOnly} onChange={setUnreadOnly} label="Unread only" />
        </div>
      </div>

      {failure && <Notice tone="danger">{failure}</Notice>}
      {state?.error && (
        <Notice tone="danger">
          {state.items.length > 0 ? `Couldn't refresh: ${state.error.message}` : state.error.message}
        </Notice>
      )}
      {!state && <Skeleton lines={5} />}

      {state && !state.error && state.items.length === 0 && (
        <EmptyState title={filtered ? "Nothing matches these filters" : "No updates yet"}>
          {filtered
            ? "Try another level or category, or turn off Unread only."
            : "Logins, order problems, instrument refreshes and system events show up here as they happen."}
        </EmptyState>
      )}

      {state && state.items.length > 0 && (
        <div className="update-list-surface">
          <ul className="update-list">
            {state.items.map((item) => (
              <UpdateItem key={item.id} item={item} onRead={() => markRead([item.id])} />
            ))}
          </ul>
          {state.nextBefore !== null && (
            <div className="table-footnote update-more">
              <Button size="sm" onClick={loadMore} busy={loadingMore} busyLabel="Loading…">
                Load more
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function UpdateItem({ item, onRead }: { item: Update; onRead: () => void }) {
  const isUnread = item.read_at === null;
  const markOnOpen = isUnread ? onRead : undefined;
  return (
    <li className={isUnread ? "update-item update-unread" : "update-item"}>
      <span className="update-dot" aria-hidden="true" />
      <div className="update-main">
        <div className="update-head">
          <h2 className="update-title">{item.title}</h2>
          <LevelBadge level={item.level} />
          {item.repeats > 0 && (
            <span
              className="chip update-repeats"
              title={`Repeated ${item.repeats} more ${item.repeats === 1 ? "time" : "times"}${
                item.last_seen_at ? `, last at ${formatIstFull(item.last_seen_at)}` : ""
              }`}
            >
              Repeated {item.repeats}×
            </span>
          )}
          {isUnread && <span className="visually-hidden">Unread</span>}
        </div>
        {item.message && <p className="update-message">{item.message}</p>}
        <p className="update-meta">
          <span>{categoryLabel(item.category)}</span>
          {item.account_id !== null && (
            <Link href={`/connections/brokers/${item.account_id}`} onClick={markOnOpen}>
              {item.account_label ?? `Account ${item.account_id}`}
            </Link>
          )}
          {item.account_id === null && item.account_label && <span>{item.account_label}</span>}
          {item.intent_id && (
            <Link href="/orders" onClick={markOnOpen} title={`Order ${item.intent_id}`}>
              View order
            </Link>
          )}
          {item.telegram.status === "sent" && (
            <span
              className="update-telegram"
              title={
                item.telegram.sent_at ? `Sent to Telegram ${formatIstFull(item.telegram.sent_at)}` : "Sent to Telegram"
              }
            >
              Sent to Telegram
            </span>
          )}
          {item.telegram.status === "failed" && (
            <span
              className="update-telegram update-telegram-failed"
              title={item.telegram.error ?? "Telegram delivery failed"}
            >
              Telegram failed
            </span>
          )}
        </p>
      </div>
      <div className="update-side">
        <time dateTime={item.created_at} title={formatIstFull(item.created_at)} className="update-time">
          {formatAgo(item.created_at)}
        </time>
        {isUnread && (
          <Button size="sm" variant="ghost" onClick={onRead}>
            Mark read
          </Button>
        )}
      </div>
    </li>
  );
}
