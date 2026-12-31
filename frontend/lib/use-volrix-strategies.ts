"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { toApiError, volrixApi, type ApiError, type VolrixAccount, type VolrixStrategy } from "./api";

const PAGE = 100;

type AccountList = { items: VolrixStrategy[]; loading: boolean; error: ApiError | null };

/** Every saved strategy of the given accounts, page by page. One account failing leaves the others alone. */
export function useVolrixStrategies(accounts: VolrixAccount[]) {
  const [lists, setLists] = useState<Record<number, AccountList>>({});
  const run = useRef({ active: false });
  const ids = accounts.map((account) => account.id).join(",");

  const load = useCallback(async (id: number, from: VolrixStrategy[]) => {
    const current = run.current;
    let items = from;
    const put = (next: Omit<AccountList, "items">) => {
      if (!current.active) return;
      setLists((lists) => {
        const had = lists[id]?.items ?? [];
        // A reload shows the old list until it has caught up, so rows don't disappear and come back.
        const keep = (next.loading || next.error) && had.length > items.length;
        return { ...lists, [id]: { ...next, items: keep ? had : items } };
      });
    };
    put({ loading: true, error: null });
    try {
      while (current.active) {
        const page = await volrixApi.strategies(id, "", { limit: PAGE, offset: items.length });
        const known = new Set(items.map((item) => item.id));
        const added = page.items.filter((item) => !known.has(item.id));
        items = [...items, ...added];
        if (added.length === 0 || items.length >= page.total) break;
        put({ loading: true, error: null });
      }
      put({ loading: false, error: null });
    } catch (reason) {
      put({ loading: false, error: toApiError(reason, "Couldn't load your strategies.") });
    }
  }, []);

  useEffect(() => {
    if (!ids) return;
    const current = { active: true };
    run.current = current;
    for (const id of ids.split(",")) void load(Number(id), []);
    return () => {
      current.active = false;
    };
  }, [ids, load]);

  const retry = (id: number) => void load(id, lists[id]?.items ?? []);
  return { lists, retry };
}
