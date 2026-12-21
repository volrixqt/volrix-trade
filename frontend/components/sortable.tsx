"use client";

import type { ReactNode } from "react";

import type { SortDir, SortState } from "@/lib/use-sort";

type SortControl<K extends string> = { sort: SortState<K> | null; toggle: (key: K) => void };

const SPOKEN: Record<SortDir, string> = { asc: "sorted ascending", desc: "sorted descending" };

export function SortArrow({ dir }: { dir: SortDir | null }) {
  return (
    <svg className="sort-arrow" data-dir={dir ?? undefined} viewBox="0 0 10 10" width="10" height="10" aria-hidden="true">
      <path d="M5 8.5V1.8M2.2 4.4 5 1.6l2.8 2.8" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function SortButton<K extends string>({
  table,
  column,
  end,
  plain,
  title,
  children,
}: {
  table: SortControl<K>;
  column: K;
  end?: boolean;
  plain?: boolean;
  title?: string;
  children: ReactNode;
}) {
  const dir = table.sort?.key === column ? table.sort.dir : null;
  return (
    <button
      type="button"
      className="sort-btn"
      data-sorted={dir ?? undefined}
      data-end={end || undefined}
      title={title}
      onClick={() => table.toggle(column)}
    >
      <span className="sort-label">{children}</span>
      <SortArrow dir={dir} />
      {plain && dir && <span className="visually-hidden">, {SPOKEN[dir]}</span>}
    </button>
  );
}

export function SortHeader<K extends string>({
  table,
  column,
  as = "th",
  className,
  end,
  title,
  children,
}: {
  table: SortControl<K>;
  column: K;
  as?: "th" | "span" | "div";
  className?: string;
  end?: boolean;
  title?: string;
  children: ReactNode;
}) {
  const dir = table.sort?.key === column ? table.sort.dir : null;
  const ariaSort = dir === "asc" ? "ascending" : dir === "desc" ? "descending" : undefined;
  const button = (
    <SortButton table={table} column={column} end={end} title={title}>
      {children}
    </SortButton>
  );
  if (as === "th") {
    return (
      <th scope="col" className={className} aria-sort={ariaSort}>
        {button}
      </th>
    );
  }
  const Cell = as;
  return (
    <Cell role="columnheader" className={className} aria-sort={ariaSort}>
      {button}
    </Cell>
  );
}
