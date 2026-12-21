"use client";

import { useCallback, useMemo, useSyncExternalStore } from "react";

export type SortDir = "asc" | "desc";
export type SortState<K extends string = string> = { key: K; dir: SortDir };
export type SortValue = string | number | boolean | Date | null | undefined;
export type SortColumns<T, K extends string = string> = Record<K, (row: T) => SortValue>;

export type SortTable<T, K extends string = string> = {
  sort: SortState<K> | null;
  toggle: (key: K) => void;
  set: (sort: SortState<K> | null) => void;
  apply: <R extends T>(rows: readonly R[]) => R[];
  compare: (a: T, b: T) => number;
};

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
const STORE_PREFIX = "volrix.sort.";
const listeners = new Set<() => void>();

function normalize(value: SortValue): number | string | null {
  if (value === null || value === undefined) return null;
  if (value instanceof Date) {
    const time = value.getTime();
    return Number.isNaN(time) ? null : time;
  }
  if (typeof value === "boolean") return value ? 1 : 0;
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  const text = value.trim();
  return text === "" || text === "—" || text === "-" ? null : text;
}

export function compareSortValues(a: SortValue, b: SortValue, dir: SortDir): number {
  const x = normalize(a);
  const y = normalize(b);
  if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
  const result = typeof x === "number" && typeof y === "number" ? x - y : collator.compare(String(x), String(y));
  if (result === 0) return 0;
  return dir === "asc" ? result : -result;
}

export function sortRows<T, R extends T, K extends string>(
  rows: readonly R[],
  columns: SortColumns<T, K>,
  sort: SortState<K> | null,
): R[] {
  if (!sort || !columns[sort.key]) return [...rows];
  const read = columns[sort.key];
  return rows
    .map((row, index) => ({ row, index, value: read(row) }))
    .sort((a, b) => compareSortValues(a.value, b.value, sort.dir) || a.index - b.index)
    .map((item) => item.row);
}

export function nextSort<K extends string>(current: SortState<K> | null, key: K): SortState<K> | null {
  if (!current || current.key !== key) return { key, dir: "asc" };
  if (current.dir === "asc") return { key, dir: "desc" };
  return null;
}

export function parseSort<K extends string>(raw: string | null, keys: readonly K[]): SortState<K> | null {
  if (!raw) return null;
  try {
    const value: unknown = JSON.parse(raw);
    if (!value || typeof value !== "object") return null;
    const { key, dir } = value as { key?: unknown; dir?: unknown };
    if (typeof key !== "string" || !(keys as readonly string[]).includes(key)) return null;
    if (dir !== "asc" && dir !== "desc") return null;
    return { key: key as K, dir };
  } catch {
    return null;
  }
}

function readStored(id: string): string | null {
  try {
    return window.localStorage.getItem(STORE_PREFIX + id);
  } catch {
    return null;
  }
}

function writeStored(id: string, sort: SortState | null) {
  try {
    if (sort) window.localStorage.setItem(STORE_PREFIX + id, JSON.stringify(sort));
    else window.localStorage.removeItem(STORE_PREFIX + id);
  } catch {}
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  window.addEventListener("storage", listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

function noSnapshot(): string | null {
  return null;
}

export function useSort<T, K extends string>(id: string, columns: SortColumns<T, K>): SortTable<T, K> {
  const raw = useSyncExternalStore(subscribe, () => readStored(id), noSnapshot);
  const keys = useMemo(() => Object.keys(columns) as K[], [columns]);
  const sort = useMemo(() => parseSort(raw, keys), [raw, keys]);
  const set = useCallback((next: SortState<K> | null) => writeStored(id, next), [id]);
  const toggle = useCallback((key: K) => writeStored(id, nextSort(parseSort(readStored(id), keys), key)), [id, keys]);
  const apply = useCallback(<R extends T>(rows: readonly R[]) => sortRows<T, R, K>(rows, columns, sort), [columns, sort]);
  const compare = useCallback(
    (a: T, b: T) => (sort && columns[sort.key] ? compareSortValues(columns[sort.key](a), columns[sort.key](b), sort.dir) : 0),
    [columns, sort],
  );
  return { sort, toggle, set, apply, compare };
}
