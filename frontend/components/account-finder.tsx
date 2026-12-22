"use client";

import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";

import type { MonitorAccount, MonitorStrategy } from "@/lib/api";
import { formatMoney } from "@/lib/monitor";

import { BrokerMark } from "./broker-mark";
import { MoneyList, plural } from "./dashboard-kit";
import { PinIcon, SearchIcon } from "./icons";
import { activeOn, activityOf } from "./strategy-status";

function matches(account: MonitorAccount, words: string[]): boolean {
  const text = [
    account.label,
    account.broker_name,
    account.broker ?? "",
    account.mode === "paper" ? "paper simulated" : "live",
    ...account.strategies.map((strategy) => strategy.name),
  ]
    .join(" ")
    .toLowerCase();
  return words.every((word) => text.includes(word));
}

export function AccountFinder({
  accounts,
  strategies,
  pinned,
  selected,
  onTogglePin,
  onPick,
}: {
  accounts: MonitorAccount[];
  strategies: MonitorStrategy[];
  pinned: number[];
  selected: number | null;
  onTogglePin: (accountId: number) => void;
  onPick: (accountId: number) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLUListElement>(null);

  const rows = useMemo(() => {
    const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
    return accounts.filter((account) => matches(account, words));
  }, [accounts, query]);
  const current = Math.max(0, Math.min(active, rows.length - 1));

  useEffect(() => {
    if (!open) return;
    function away(event: MouseEvent) {
      if (box.current && !box.current.contains(event.target as Node)) setOpen(false);
    }
    function escape(event: globalThis.KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    list.current?.querySelector(`[data-index="${current}"]`)?.scrollIntoView({ block: "nearest" });
  }, [open, current]);

  function toggle() {
    if (!open) {
      setQuery("");
      setActive(0);
    }
    setOpen(!open);
  }

  function pick(accountId: number) {
    setOpen(false);
    onPick(accountId);
  }

  function onKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      setActive(rows.length ? (current + step + rows.length) % rows.length : 0);
    } else if (event.key === "Enter" && rows[current]) {
      event.preventDefault();
      pick(rows[current].account_id);
    }
  }

  const pinnedCount = accounts.filter((account) => pinned.includes(account.account_id)).length;

  return (
    <div className="af" ref={box}>
      <button
        type="button"
        className="af-trigger"
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-label="Search accounts"
        title="Search accounts"
        onClick={toggle}
      >
        <SearchIcon size={13} />
      </button>
      {open && (
        <div className="af-panel" role="dialog" aria-label="Search accounts">
          <label className="af-search">
            <SearchIcon size={14} />
            <input
              autoFocus
              type="search"
              value={query}
              placeholder="Search by account, broker or strategy"
              aria-label="Search accounts"
              aria-controls="af-list"
              onChange={(event) => {
                setQuery(event.target.value);
                setActive(0);
              }}
              onKeyDown={onKey}
            />
          </label>
          {rows.length === 0 ? (
            <p className="af-empty">No account matches “{query.trim()}”</p>
          ) : (
            <ul className="af-list" id="af-list" ref={list}>
              {rows.map((account, index) => {
                const paper = account.mode === "paper";
                const isPinned = pinned.includes(account.account_id);
                const { running, waiting } = activityOf(activeOn(account.account_id, strategies));
                const detail = [
                  paper ? "Paper" : account.broker_name !== account.label ? account.broker_name : null,
                  account.open_legs ? plural(account.open_legs, "open leg") : null,
                  running.length ? `${running.length} running` : null,
                  waiting.length ? `${waiting.length} waiting` : null,
                ]
                  .filter(Boolean)
                  .join(" · ");
                return (
                  <li
                    key={account.account_id}
                    className="af-row"
                    data-index={index}
                    data-active={index === current || undefined}
                    data-selected={selected === account.account_id || undefined}
                    onMouseEnter={() => setActive(index)}
                  >
                    <button type="button" className="af-pick" onClick={() => pick(account.account_id)}>
                      <BrokerMark broker={account.broker ?? "paper"} size="sm" />
                      <span className="af-name">
                        <span className="af-label">
                          {!paper && (
                            <span
                              className="db-dot"
                              data-tone={account.logged_in ? "ok" : "warn"}
                              title={account.logged_in ? "Logged in" : "Not logged in"}
                            />
                          )}
                          {account.label}
                        </span>
                        {detail && <span className="af-detail">{detail}</span>}
                      </span>
                      <span className="af-pnl">
                        <MoneyList money={account.money} empty={formatMoney(0, "INR")} />
                      </span>
                    </button>
                    <button
                      type="button"
                      className="af-pin"
                      aria-pressed={isPinned}
                      aria-label={isPinned ? `Unpin ${account.label}` : `Pin ${account.label}`}
                      title={isPinned ? "Unpin" : "Pin to the front"}
                      onClick={() => onTogglePin(account.account_id)}
                    >
                      <PinIcon size={14} filled={isPinned} />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
          <div className="af-foot">
            <span>
              {plural(accounts.length, "account")}
              {pinnedCount > 0 && ` · ${pinnedCount} pinned`}
            </span>
            <span className="af-keys">
              <kbd>↑</kbd>
              <kbd>↓</kbd> move <kbd>↵</kbd> show
            </span>
          </div>
        </div>
      )}
    </div>
  );
}
