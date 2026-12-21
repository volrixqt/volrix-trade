"use client";

import Link from "next/link";
import { useState } from "react";

import type {
  AccountPreview,
  SelectionPreview,
  StreamPreview,
  StreamSelection,
  StreamSelectionInput,
  StreamStatus,
  UnlistedGroup,
} from "@/lib/api";
import { formatCount } from "@/lib/format";

import { CloseIcon } from "./icons";
import { Button } from "./ui";

export type IssueFix =
  | {
      kind: "patch";
      label: string;
      target: number;
      body: Partial<StreamSelectionInput>;
      question: string;
      effect: string;
    }
  | { kind: "link"; label: string; href: string };

export type StreamIssue = {
  key: string;
  text: string;
  fixes: IssueFix[];
  dismiss?: string;
  covers?: RegExp;
};

export type IssueMap = { bySelection: Map<number, StreamIssue[]>; general: StreamIssue[] };

type Live = {
  active: number;
  standby: number;
  connections: number;
  full: boolean;
  error: string | null;
};

const expiryDay = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });

function plural(count: number, one: string, many = `${one}s`): string {
  return `${formatCount(count)} ${count === 1 ? one : many}`;
}

function names(items: string[]): string {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

function quoted(name: string): string {
  return `“${name}”`;
}

function liveByAccount(status: StreamStatus | null, accounts: Map<number, AccountPreview>): Map<number, Live> {
  const out = new Map<number, Live>();
  for (const connection of status?.connections ?? []) {
    const found = out.get(connection.account_id) ?? { active: 0, standby: 0, connections: 0, full: true, error: null };
    found.active += connection.active;
    found.standby += connection.standby;
    found.connections += 1;
    found.full = found.full && connection.instruments >= connection.capacity;
    found.error = found.error ?? connection.error;
    out.set(connection.account_id, found);
  }
  for (const [id, live] of out) {
    const limit = accounts.get(id)?.max_connections ?? live.connections;
    live.full = live.full && live.connections >= limit;
  }
  return out;
}

function capped(values: Map<number, number>, total: number): Map<number, number> {
  let left = total;
  const out = new Map<number, number>();
  for (const [id, value] of values) {
    const take = Math.min(value, left);
    if (take > 0) out.set(id, take);
    left -= take;
  }
  return out;
}

function counts(preview: SelectionPreview): Map<number, number> {
  return new Map(preview.per_account.map((item) => [item.account_id, item.count]));
}

function listed(preview: SelectionPreview, id: number): number | null {
  const table = preview.listed_by;
  if (!table) return null;
  return table[String(id)] ?? 0;
}

function spare(account: AccountPreview): number {
  return Math.max(0, account.capacity - account.used);
}

export function appliedText(status: StreamStatus | null): string {
  return status?.running
    ? "The running stream applies it within seconds."
    : "It applies when the stream starts.";
}

function strikeText(value: string | null): string {
  return value === null ? "" : Number(value).toLocaleString("en-IN");
}

function describeUnlisted(groups: UnlistedGroup[]): string {
  const byName = new Map<string, UnlistedGroup[]>();
  for (const group of groups) byName.set(group.name, [...(byName.get(group.name) ?? []), group]);
  const parts = [...byName].map(([name, items]) => {
    const count = items.reduce((sum, item) => sum + item.count, 0);
    const days = items
      .map((item) => item.expiry)
      .filter((day): day is string => day !== null)
      .filter((day, index, all) => all.indexOf(day) === index)
      .map((day) => expiryDay.format(new Date(`${day}T00:00:00Z`)));
    const when = days.length > 0 ? ` ${days.join(" & ")}` : "";
    if (items.every((item) => item.kind === "options")) {
      const lows = items.map((item) => item.low).filter((value): value is string => value !== null);
      const highs = items.map((item) => item.high).filter((value): value is string => value !== null);
      const low = lows.length > 0 ? String(Math.min(...lows.map(Number))) : null;
      const high = highs.length > 0 ? String(Math.max(...highs.map(Number))) : null;
      const range = low === null ? "" : low === high ? ` ${strikeText(low)}` : ` ${strikeText(low)}–${strikeText(high)}`;
      return `${formatCount(count)} ${name}${when} ${count === 1 ? "option" : "options"}, strike${low === high ? "" : "s"}${range}`;
    }
    if (items.every((item) => item.kind === "futures")) {
      return `${formatCount(count)} ${name}${when} ${count === 1 ? "future" : "futures"}`;
    }
    return `${formatCount(count)} ${name} ${count === 1 ? "contract" : "contracts"}`;
  });
  return names(parts);
}

export function streamIssues(
  selections: StreamSelection[],
  preview: StreamPreview | undefined,
  status: StreamStatus | null,
): IssueMap {
  const result: IssueMap = { bySelection: new Map(), general: [] };
  if (!preview) return result;
  const accounts = new Map(preview.accounts.map((account) => [account.id, account]));
  const label = (id: number) => accounts.get(id)?.label ?? `Account #${id}`;
  const plans = new Map(preview.selections.filter((s) => s.id !== null).map((s) => [s.id as number, s]));
  const running = Boolean(status?.running);
  const live = liveByAccount(status, accounts);
  const applied = appliedText(status);
  const seconds = running ? "They start streaming within seconds." : "They stream from the next start.";

  const gaps = new Map<number, number>();
  if (running && status && status.hub.unplaced > 0) {
    for (const [id, routed] of Object.entries(status.hub.active_by_account)) {
      const gap = routed - (live.get(Number(id))?.active ?? 0);
      if (gap > 0) gaps.set(Number(id), gap);
    }
  }
  const missing = capped(gaps, status?.hub.unplaced ?? 0);

  const hotWanted = new Map<number, number>();
  for (const selection of selections) {
    const plan = plans.get(selection.id);
    const backup = selection.backup_account_id;
    if (!plan || !selection.enabled || !selection.hot_backup || backup === null) continue;
    const carried = plan.per_account
      .filter((item) => item.account_id !== backup)
      .reduce((sum, item) => sum + item.count, 0);
    hotWanted.set(backup, (hotWanted.get(backup) ?? 0) + carried);
  }
  const hotGaps = new Map<number, number>();
  if (running && status && (status.hub.hot_unplaced ?? 0) > 0) {
    for (const [id, wanted] of hotWanted) {
      const standby = live.get(id)?.standby ?? 0;
      const gap = wanted - standby;
      if (standby > 0 && gap > 0) hotGaps.set(id, gap);
    }
  }
  const hotMissing = capped(hotGaps, status?.hub.hot_unplaced ?? 0);

  const remove = (selection: StreamSelection, plan: SelectionPreview, id: number, gap: number): IssueFix | null => {
    const rest = selection.accounts.filter((other) => other !== id);
    if (rest.length === 0) return null;
    const carried = counts(plan).get(id) || gap;
    const to = rest.length <= 3 ? names(rest.map(label)) : `the other ${rest.length} accounts`;
    return {
      kind: "patch",
      label: `Remove ${label(id)} from this selection`,
      target: selection.id,
      body: { accounts: rest },
      question: `Remove ${label(id)} from ${quoted(selection.name)}?`,
      effect: `${carried > 0 ? `Its ${plural(carried, "instrument")} move to ${to}.` : `Nothing moves: it carries none of them.`} ${applied}`,
    };
  };

  const addable = (selection: StreamSelection, plan: SelectionPreview) =>
    preview.accounts
      .filter(
        (account) =>
          account.logged_in &&
          !selection.accounts.includes(account.id) &&
          account.id !== selection.backup_account_id &&
          !live.get(account.id)?.error &&
          spare(account) > 0 &&
          (listed(plan, account.id) ?? 0) > 0,
      )
      .sort((a, b) => (listed(plan, b.id) ?? 0) - (listed(plan, a.id) ?? 0) || spare(b) - spare(a));

  const add = (selection: StreamSelection, account: AccountPreview, what: string, free: boolean): IssueFix => ({
    kind: "patch",
    label: `Add ${account.label}${free ? ` (${formatCount(spare(account))} free)` : ""}`,
    target: selection.id,
    body: { accounts: [...selection.accounts, account.id] },
    question: `Add ${account.label} to ${quoted(selection.name)}?`,
    effect: `${what} ${seconds} The selection is then shared across ${names([...selection.accounts.map(label), account.label])}.`,
  });

  const placedMissing = new Map(missing);
  const carried = new Set<number>();
  for (const selection of selections) {
    const plan = plans.get(selection.id);
    if (!plan || !selection.enabled) continue;
    for (const item of plan.per_account) if (item.count > 0) carried.add(item.account_id);
  }

  for (const selection of selections) {
    const plan = plans.get(selection.id);
    if (!plan || !selection.enabled) continue;
    const issues: StreamIssue[] = [];
    const share = counts(plan);
    const streamed = plan.per_account.reduce((sum, item) => sum + item.count, 0);

    for (const id of selection.accounts) {
      const account = accounts.get(id);
      if (!account) continue;
      const left = placedMissing.get(id) ?? 0;
      const gap = carried.has(id) ? Math.min(left, share.get(id) ?? 0) : left;
      if (gap > 0) placedMissing.set(id, left - gap);
      const state = live.get(id);
      const drop = remove(selection, plan, id, gap);
      const fixes = (...items: (IssueFix | null)[]) => items.filter((item): item is IssueFix => item !== null);
      const none = listed(plan, id) === 0 && plan.instruments > 0;

      if (!account.logged_in) {
        const n = gap || share.get(id) || 0;
        issues.push({
          key: `login-${id}`,
          text: `${label(id)} isn't logged in${n > 0 ? `: ${plural(n, "instrument")} in this selection have no source.` : "."}`,
          fixes: fixes({ kind: "link", label: "Log in", href: `/connections/brokers?account=${id}` }, drop),
          covers: /isn't logged in, so it can't stream until it is\.$/,
        });
        continue;
      }
      if (gap > 0) {
        if (!state) {
          issues.push({
            key: `down-${id}`,
            text: `${label(id)} isn't streaming: ${plural(gap, "instrument")} in this selection have no source.${none ? ` Its instrument list has none of them today.` : ""}`,
            fixes: fixes(
              drop,
              none ? { kind: "link", label: "Instrument lists", href: "/settings?tab=instruments" } : null,
            ),
          });
        } else if (state.full) {
          const hot = selections.filter((other) => other.enabled && other.hot_backup && other.backup_account_id === id);
          const room = addable(selection, plan)[0];
          issues.push({
            key: `full-${id}`,
            text: `${label(id)} is full: ${plural(gap, "instrument")} in this selection aren't streamed.${
              hot.length > 0 && state.standby > 0
                ? ` Its connections hold the hot backup for ${names(hot.map((other) => quoted(other.name)))}.`
                : ""
            }`,
            fixes: fixes(
              hot.length > 0 && state.standby > 0
                ? {
                    kind: "patch",
                    label: `Make the backup of ${quoted(hot[0].name)} cold`,
                    target: hot[0].id,
                    body: { hot_backup: false },
                    question: `Make ${label(id)} a cold backup for ${quoted(hot[0].name)}?`,
                    effect: `${label(id)} stops holding standby subscriptions and connects only when a primary drops, which is slower; the room it frees goes to these ${plural(gap, "instrument")}. ${applied}`,
                  }
                : room
                  ? add(selection, room, `The selection gets ${room.label}'s room as well.`, true)
                  : null,
            ),
          });
        } else {
          issues.push({
            key: `unlisted-${id}`,
            text: `${label(id)} couldn't subscribe ${plural(gap, "instrument")} in this selection: its broker doesn't list them.`,
            fixes: fixes(drop),
          });
        }
        continue;
      }
      if (none) {
        issues.push({
          key: `none-${id}`,
          text: `${label(id)} streams nothing here: its instrument list has none of these instruments today.`,
          fixes: fixes(drop, { kind: "link", label: "Instrument lists", href: "/settings?tab=instruments" }),
        });
        continue;
      }
      if (running && state?.error && (share.get(id) ?? 0) > 0) {
        issues.push({
          key: `error-${id}`,
          text: `${label(id)} reports an error: ${state.error}`,
          fixes: fixes(drop),
        });
      }
    }

    if (plan.unavailable > 0) {
      const at = names(selection.accounts.filter((id) => accounts.get(id)?.logged_in).map(label)) || "these accounts";
      const groups = plan.unlisted ?? [];
      const by = Object.entries(plan.unavailable_by ?? {}).sort((a, b) => b[1] - a[1]);
      const what =
        groups.length > 0
          ? describeUnlisted(groups)
          : by.length > 0
            ? `${formatCount(plan.unavailable)} ${names(by.map(([name]) => name))} contract${plan.unavailable === 1 ? "" : "s"}`
            : plural(plan.unavailable, "instrument");
      const are = plan.unavailable === 1 ? "isn't" : "aren't";
      const near = groups.filter(
        (group) => group.kind !== "options" || (group.nearest !== null && group.nearest <= selection.strikes),
      );
      const nearCount = near.reduce((sum, group) => sum + group.count, 0);
      const window = near.some((group) => group.kind === "options")
        ? `near the money (within ±${selection.strikes} strikes of the ATM)`
        : "futures";
      if (nearCount === 0) {
        const text = `${what} ${are} listed at ${at}; they're skipped.`;
        issues.push({ key: "unavailable", text, fixes: [], dismiss: text, covers: /aren't listed at .* and are left out/ });
      } else {
        const text =
          nearCount === plan.unavailable
            ? `${what} ${are} listed at ${at} and get no data, though ${plan.unavailable === 1 ? "it's" : "they're"} ${window}.`
            : `${what} ${are} listed at ${at} and get no data. Among them, ${describeUnlisted(near)} ${nearCount === 1 ? "is" : "are"} ${window}.`;
        issues.push({
          key: "unavailable",
          text,
          fixes: [{ kind: "link", label: "Instrument lists", href: "/settings?tab=instruments" }],
          covers: /aren't listed at .* and are left out/,
        });
      }
    }

    if (plan.unassigned > 0) {
      const own = selection.accounts.filter((id) => accounts.get(id)?.logged_in);
      const who = own.length === 1 ? `${label(own[0])} is` : "The accounts in this selection are";
      const room = addable(selection, plan)[0];
      issues.push({
        key: "unassigned",
        text: `${who} full: ${plural(plan.unassigned, "instrument")} aren't streamed.`,
        fixes: room ? [add(selection, room, `${room.label} has room for ${formatCount(spare(room))} more.`, false)] : [],
        covers: /don't fit/,
      });
    }

    const backupId = selection.backup_account_id;
    const backup = backupId !== null ? accounts.get(backupId) : undefined;
    if (backup && backupId !== null) {
      if (!backup.logged_in) {
        issues.push({
          key: "backup-login",
          text: `Backup ${backup.label} isn't logged in, so nothing can move to it if a primary drops.`,
          fixes: [{ kind: "link", label: "Log in", href: `/connections/brokers?account=${backupId}` }],
          covers: /^Backup .* isn't logged in\.$/,
        });
      } else if (selection.hot_backup) {
        const left = hotMissing.get(backupId) ?? 0;
        const short =
          running && (live.get(backupId)?.standby ?? 0) > 0
            ? Math.min(left, streamed)
            : plan.backup && !plan.backup.ok
              ? Math.max(0, plan.backup.needed - plan.backup.spare)
              : 0;
        if (running && short > 0) hotMissing.set(backupId, left - short);
        if (short > 0) {
          const candidates = preview.accounts
            .filter(
              (account) =>
                account.logged_in &&
                account.id !== backupId &&
                !selection.accounts.includes(account.id) &&
                !live.get(account.id)?.error &&
                (listed(plan, account.id) ?? 0) >= streamed &&
                spare(account) > spare(backup),
            )
            .sort((a, b) => spare(b) - spare(a));
          const other = candidates[0];
          issues.push({
            key: "backup-full",
            text: `Backup ${backup.label} is full: ${plural(short, "instrument")} have no backup.`,
            fixes: [
              ...(other
                ? [
                    {
                      kind: "patch" as const,
                      label: `Use ${other.label} as backup (${formatCount(spare(other))} free)`,
                      target: selection.id,
                      body: { backup_account_id: other.id },
                      question: `Use ${other.label} as the backup for ${quoted(selection.name)}?`,
                      effect: `${other.label} lists all ${formatCount(streamed)} and has room for ${formatCount(spare(other))} more; ${backup.label} stops backing up this selection. Instruments already on the backup stay served while they move. ${applied}`,
                    },
                  ]
                : []),
              {
                kind: "patch",
                label: "Make it a cold backup",
                target: selection.id,
                body: { hot_backup: false },
                question: `Make ${backup.label} a cold backup for ${quoted(selection.name)}?`,
                effect: `${backup.label} connects only when a primary drops, so the switch is slower, and only what fits then moves. ${applied}`,
              },
            ],
            covers: /^Backup .* has room for \d+ more but would need/,
          });
        }
      }
    }

    if (issues.length > 0) result.bySelection.set(selection.id, issues);
  }

  for (const [id, left] of placedMissing) {
    if (left <= 0) continue;
    const state = live.get(id);
    const why = !state
      ? "it has no connection"
      : state.full
        ? "its connections are full"
        : "its broker doesn't list them";
    result.general.push({
      key: `stream-${id}`,
      text: `${plural(left, "instrument")} on ${label(id)} aren't streamed (${why}). No selection puts them on ${label(id)} any more; the running stream re-plans at the next saved change or start.`,
      fixes: [],
    });
  }
  return result;
}

export function issueCount(map: IssueMap, dismissed: (id: number, text: string) => boolean): number {
  let total = map.general.length;
  for (const [id, issues] of map.bySelection)
    total += issues.filter((issue) => !issue.dismiss || !dismissed(id, issue.dismiss)).length;
  return total;
}

export function IssueList({
  issues,
  selectionId,
  dismissed,
  onDismiss,
  onPatch,
}: {
  issues: StreamIssue[];
  selectionId?: number;
  dismissed: (id: number, text: string) => boolean;
  onDismiss: (id: number, text: string) => void;
  onPatch: (target: number, body: Partial<StreamSelectionInput>) => Promise<void>;
}) {
  const [open, setOpen] = useState<{ issue: string; fix: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const shown = issues.filter(
    (issue) => !(issue.dismiss && selectionId !== undefined && dismissed(selectionId, issue.dismiss)),
  );
  if (shown.length === 0) return null;

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setFailure(null);
    try {
      await action();
      setOpen(null);
    } catch (error) {
      setFailure(error instanceof Error ? error.message : "That didn't work. Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <ul className="sp-issues" aria-label="Issues">
      {shown.map((issue) => {
        const chosen = open?.issue === issue.key ? open.fix : -1;
        const picked = chosen >= 0 ? issue.fixes[chosen] : undefined;
        return (
          <li key={issue.key} className="sp-issue" data-stream-issue>
            <div className="sp-issue-line">
              <span className="sp-issue-text">{issue.text}</span>
              {issue.fixes.length > 0 && (
                <span className="sp-issue-fixes">
                  {issue.fixes.map((fix, index) =>
                    fix.kind === "link" ? (
                      <Link key={fix.label} className="button button-secondary button-sm" href={fix.href}>
                        {fix.label}
                      </Link>
                    ) : (
                      <Button
                        key={fix.label}
                        size="sm"
                        variant="secondary"
                        aria-expanded={chosen === index}
                        disabled={busy}
                        onClick={() => {
                          setFailure(null);
                          setOpen(chosen === index ? null : { issue: issue.key, fix: index });
                        }}
                      >
                        {fix.label}
                      </Button>
                    ),
                  )}
                </span>
              )}
              {issue.dismiss && selectionId !== undefined && (
                <button
                  type="button"
                  className="sp-alert-close"
                  aria-label="Dismiss"
                  title="Dismiss"
                  onClick={() => onDismiss(selectionId, issue.dismiss as string)}
                >
                  <CloseIcon size={14} />
                </button>
              )}
            </div>
            {picked && picked.kind === "patch" && (
              <div className="sp-issue-confirm" role="group" aria-label={picked.label}>
                <p>
                  <strong>{picked.question}</strong> {picked.effect}
                </p>
                {failure && <p className="sp-issue-failure">{failure}</p>}
                <span className="sp-issue-buttons">
                  <Button size="sm" variant="ghost" disabled={busy} onClick={() => setOpen(null)}>
                    Cancel
                  </Button>
                  <Button
                    size="sm"
                    variant="primary"
                    busy={busy}
                    busyLabel="Saving…"
                    disabled={busy}
                    onClick={() => void run(() => onPatch(picked.target, picked.body))}
                  >
                    Save
                  </Button>
                </span>
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}
