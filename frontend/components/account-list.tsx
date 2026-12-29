"use client";

import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ApiError, api, type Account, type AccountFunds, type Broker, type InstrumentSourceStatus } from "@/lib/api";
import { needsForce } from "@/lib/in-use";
import { useApi } from "@/lib/use-api";
import { useSort, type SortColumns } from "@/lib/use-sort";

import {
  BrokerRow,
  BrokerTableHead,
  fundsFigure,
  istClock,
  loginWay,
  sessionOrder,
  type BrokerColumn,
  type RowActions,
  type RowBusy,
  type RowConfirm,
  type RowNote,
} from "./broker-table";
import { AccountDetail } from "./account-detail";
import { AddBroker } from "./add-broker";
import { ConnDialog } from "./conn-dialog";
import { ConfirmDialog, type ConfirmSpec, type Outcome } from "./dashboard-kit";
import { useFunds, useShownFunds } from "./funds";
import { useInstrumentStatus } from "./instrument-status";
import { KillSwitchDialog } from "./kill-switch";
import { Button, EmptyState, Notice, PageHeader, Skeleton } from "./ui";

type Banner = { tone: "success" | "warning" | "danger"; text: string };

function failure(error: unknown, fallback: string) {
  return error instanceof ApiError ? error.message : fallback;
}

function MasterListNotice({ master, onRetry }: { master?: InstrumentSourceStatus; onRetry: () => void }) {
  if (!master) return null;
  if (!master.last_error && (master.up_to_date || !master.last_success_at)) return null;
  return (
    <Notice tone={master.last_error ? "danger" : "warning"}>
      The master instrument list ({master.name}){" "}
      {master.last_error ? `failed: ${master.last_error}` : "hasn't updated today"}. Every broker&apos;s symbols are
      matched to it.{" "}
      <button type="button" className="link-button" onClick={onRetry}>
        Update now
      </button>
    </Notice>
  );
}

const PAGE = "/connections/brokers";

function setQuery(query: Record<string, string> | null) {
  window.history.replaceState(null, "", query ? `${PAGE}?${new URLSearchParams(query)}` : PAGE);
}

export function AccountList() {
  const params = useSearchParams();
  const adding = params.has("add");
  const openId = Number(params.get("account")) || null;
  const accounts = useApi<Account[]>("/accounts");
  const brokers = useApi<Broker[]>("/brokers");
  const funds = useFunds<AccountFunds[]>("/funds");
  const instruments = useInstrumentStatus();
  const [fundsById, setFundsById] = useState<Record<number, AccountFunds>>({});
  const [busy, setBusy] = useState<Record<number, RowBusy>>({});
  const [notes, setNotes] = useState<Record<number, RowNote>>({});
  const [confirms, setConfirms] = useState<Record<number, RowConfirm>>({});
  const [banner, setBanner] = useState<Banner | null>(null);
  const [forcing, setForcing] = useState<ConfirmSpec | null>(null);
  const [loggingInAll, setLoggingInAll] = useState(false);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [bulkBusy, setBulkBusy] = useState(false);
  const [killFor, setKillFor] = useState<number[] | null>(null);
  const awaitingRedirect = useRef(false);
  const list = accounts.data;
  const { setData: setAccounts, reload: reloadAccounts } = accounts;

  useEffect(() => {
    if (!funds.data) return;
    const next: Record<number, AccountFunds> = {};
    for (const entry of funds.data) next[entry.account_id] = entry;
    const timer = window.setTimeout(() => setFundsById(next), 0);
    return () => window.clearTimeout(timer);
  }, [funds.data]);

  useEffect(() => {
    function onFocus() {
      if (!awaitingRedirect.current) return;
      awaitingRedirect.current = false;
      reloadAccounts();
      funds.reload();
    }
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [reloadAccounts, funds]);

  const latest = useRef<Account[] | undefined>(list);
  useEffect(() => {
    latest.current = list;
  }, [list]);

  const replace = useCallback(
    (updated: Account) => {
      const rows = latest.current ?? [];
      const next = rows.map((row) => (row.id === updated.id ? updated : row));
      latest.current = next;
      setAccounts(next);
    },
    [setAccounts],
  );

  const refreshFunds = useCallback(async (id: number) => {
    try {
      const entry = await api<AccountFunds>(`/accounts/${id}/funds`);
      setFundsById((current) => ({ ...current, [id]: entry }));
    } catch {
      return;
    }
  }, []);

  function setRow<T>(
    setter: (fn: (current: Record<number, T>) => Record<number, T>) => void,
    id: number,
    value: T | null,
  ) {
    setter((current) => {
      const next = { ...current };
      if (value === null) delete next[id];
      else next[id] = value;
      return next;
    });
  }

  const brokerOf = (account: Account) => brokers.data?.find((broker) => broker.id === account.broker);

  async function run(account: Account, action: RowBusy, call: () => Promise<void>) {
    setRow(setBusy, account.id, action);
    setRow<RowNote>(setNotes, account.id, null);
    try {
      await call();
    } finally {
      setRow<RowBusy>(setBusy, account.id, null);
    }
  }

  async function autoLogin(account: Account): Promise<boolean> {
    let ok = false;
    await run(account, "auto", async () => {
      try {
        const updated = await api<Account>(`/accounts/${account.id}/login/auto`, { method: "POST" });
        replace(updated);
        ok = true;
        void refreshFunds(account.id);
      } catch (error) {
        const way = loginWay(account, brokerOf(account));
        setRow<RowNote>(setNotes, account.id, {
          tone: "danger",
          text: `Automatic login failed: ${failure(error, "the broker didn't answer.")}${
            way.redirect ? ` You can log in on ${account.broker_name}'s page instead.` : ""
          }`,
          fallback: way.redirect,
        });
        reloadAccounts();
      }
    });
    return ok;
  }

  async function redirectLogin(account: Account) {
    const tab = window.open("about:blank", "_blank");
    await run(account, "manual", async () => {
      try {
        const { url } = await api<{ url: string }>(`/accounts/${account.id}/login/manual`, { method: "POST" });
        if (tab) {
          tab.opener = null;
          tab.location.href = url;
          awaitingRedirect.current = true;
          setRow<RowNote>(setNotes, account.id, {
            tone: "info",
            text: `Finish logging in on ${account.broker_name}'s page in the new tab. This row updates when you come back.`,
            paste: true,
          });
        } else {
          window.location.assign(url);
        }
      } catch (error) {
        tab?.close();
        setRow<RowNote>(setNotes, account.id, {
          tone: "danger",
          text: failure(error, "Couldn't start the login."),
        });
      }
    });
  }

  function login(account: Account) {
    const way = loginWay(account, brokerOf(account));
    if (way.auto) void autoLogin(account);
    else if (way.code) setQuery({ account: String(account.id) });
    else if (way.redirect) void redirectLogin(account);
  }

  async function loginAll() {
    await loginMany(list ?? []);
  }

  async function loginMany(pool: Account[]) {
    const rows = pool.filter((row) => !row.disabled && row.session.status !== "active");
    const targets = rows.filter((row) => !loginWay(row, brokerOf(row)).simulated);
    const automatic = targets.filter((row) => loginWay(row, brokerOf(row)).auto);
    const manual = targets.filter((row) => !loginWay(row, brokerOf(row)).auto);
    setBanner(null);
    setLoggingInAll(true);
    for (const row of manual) {
      setRow<RowNote>(setNotes, row.id, {
        tone: "warning",
        text: row.code_login
          ? "This account needs a verification code: use Log in on this row."
          : `${row.broker_name} needs its own login page: use Log in on this row.`,
      });
    }
    const results = await Promise.all(automatic.map((row) => autoLogin(row)));
    setLoggingInAll(false);
    const done = results.filter(Boolean).length;
    const failed = automatic.length - done;
    const parts = [];
    if (automatic.length > 0) parts.push(`Logged in ${done} of ${automatic.length} automatically.`);
    if (failed > 0) parts.push(`${failed} failed; see the row${failed === 1 ? "" : "s"} below.`);
    if (manual.length > 0)
      parts.push(
        `${manual.map((row) => row.label).join(", ")} ${manual.length === 1 ? "needs" : "need"} a login from ${manual.length === 1 ? "its row" : "their rows"}.`,
      );
    setBanner({
      tone: failed > 0 ? "danger" : manual.length > 0 ? "warning" : "success",
      text: parts.join(" ") || "Every account is already logged in.",
    });
  }

  function upsert(account: Account) {
    const rows = latest.current ?? [];
    if (rows.some((row) => row.id === account.id)) {
      replace(account);
      return;
    }
    const next = [...rows, account];
    latest.current = next;
    setAccounts(next);
    void refreshFunds(account.id);
  }

  function actionsFor(account: Account): RowActions {
    const confirm = confirms[account.id];
    return {
      openDetail: () => setQuery({ account: String(account.id) }),
      login: () => login(account),
      loginAuto: () => void autoLogin(account),
      loginRedirect: () => void redirectLogin(account),
      checkSession: () =>
        void run(account, "check", async () => {
          try {
            const updated = await api<Account>(`/accounts/${account.id}/session/check`, { method: "POST" });
            replace(updated);
            setRow<RowNote>(
              setNotes,
              account.id,
              updated.session.status === "active"
                ? { tone: "success", text: `${account.broker_name} accepted the session.` }
                : { tone: "danger", text: updated.last_error ?? "The session is no longer valid. Log in again." },
            );
          } catch (error) {
            setRow<RowNote>(setNotes, account.id, { tone: "danger", text: failure(error, "Couldn't check.") });
          }
        }),
      logout: () =>
        void run(account, "logout", async () => {
          const path = `/accounts/${account.id}/logout`;
          try {
            replace(await api<Account>(path, { method: "POST" }));
          } catch (error) {
            if (needsForce(error)) {
              setForcing({
                title: `Log out of ${account.label}?`,
                lines: [error.message],
                confirm: "Do it anyway",
                danger: true,
                run: async () => {
                  replace(await api<Account>(`${path}?force=true`, { method: "POST" }));
                  return { text: "Logged out." };
                },
              });
              return;
            }
            setRow<RowNote>(setNotes, account.id, { tone: "danger", text: failure(error, "Couldn't log out.") });
          }
        }),
      enable: () =>
        void run(account, "enable", async () => {
          try {
            replace(await api<Account>(`/accounts/${account.id}/enable`, { method: "POST" }));
            void refreshFunds(account.id);
          } catch (error) {
            setRow<RowNote>(setNotes, account.id, { tone: "danger", text: failure(error, "Couldn't enable.") });
          }
        }),
      ask: (value) => setRow(setConfirms, account.id, value),
      confirm: () =>
        void run(account, confirm === "delete" ? "delete" : "disable", async () => {
          try {
            if (confirm === "delete") {
              await api(`/accounts/${account.id}`, { method: "DELETE" });
              const rows = (latest.current ?? []).filter((row) => row.id !== account.id);
              latest.current = rows;
              setAccounts(rows);
              setBanner({ tone: "success", text: `Deleted ${account.label}.` });
            } else {
              replace(await api<Account>(`/accounts/${account.id}/disable`, { method: "POST" }));
            }
          } catch (error) {
            setRow<RowNote>(setNotes, account.id, { tone: "danger", text: failure(error, "That didn't work.") });
          } finally {
            setRow<RowConfirm>(setConfirms, account.id, null);
          }
        }),
      updateInstruments: () => void instruments.start(account.broker),
      dismiss: () => setRow<RowNote>(setNotes, account.id, null),
    };
  }

  const chosen = (list ?? []).filter((row) => selected.has(row.id));
  const simulatedRow = (row: Account) => loginWay(row, brokerOf(row)).simulated;
  const toLogIn = chosen.filter((row) => !row.disabled && row.session.status !== "active" && !simulatedRow(row));
  const toCheck = chosen.filter((row) => row.session.status === "active" && !simulatedRow(row));
  const toLogOut = toCheck;
  const toDisable = chosen.filter((row) => !row.disabled && row.broker !== "paper");
  const toEnable = chosen.filter((row) => row.disabled);

  function pick(id: number) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function labels(rows: Account[]): string {
    return rows.map((row) => row.label).join(", ");
  }

  function counted(count: number, one: string, many = `${one}s`): string {
    return `${count} ${count === 1 ? one : many}`;
  }

  async function each(
    rows: Account[],
    action: RowBusy,
    call: (row: Account) => Promise<Account>,
  ): Promise<{ done: Account[]; failed: { row: Account; error: unknown }[] }> {
    const done: Account[] = [];
    const failed: { row: Account; error: unknown }[] = [];
    await Promise.all(
      rows.map((row) =>
        run(row, action, async () => {
          try {
            const updated = await call(row);
            replace(updated);
            done.push(updated);
          } catch (error) {
            failed.push({ row, error });
          }
        }),
      ),
    );
    return { done, failed };
  }

  function noteFailures(failed: { row: Account; error: unknown }[], fallback: string) {
    for (const item of failed)
      setRow<RowNote>(setNotes, item.row.id, { tone: "danger", text: failure(item.error, fallback) });
  }

  function summary(what: string, total: number, done: number, extra = ""): Outcome {
    const failed = total - done;
    return {
      text: `${what} ${done} of ${counted(total, "account")}.${failed ? ` ${failed} failed; see the rows.` : ""}${extra}`,
      failed: failed > 0,
    };
  }

  function bulkLogout(rows: Account[]) {
    setForcing({
      title: `Log out of ${counted(rows.length, "account")}?`,
      danger: true,
      lines: [
        <>
          Ends the broker session of <strong>{labels(rows)}</strong>. Strategies on them can&apos;t place orders
          until they log in again.
        </>,
      ],
      confirm: `Log out ${counted(rows.length, "account")}`,
      run: async () => {
        const { done, failed } = await each(rows, "logout", (row) =>
          api<Account>(`/accounts/${row.id}/logout`, { method: "POST" }),
        );
        const blocked = failed.filter((item) => needsForce(item.error));
        noteFailures(
          failed.filter((item) => !needsForce(item.error)),
          "Couldn't log out.",
        );
        if (blocked.length > 0) {
          window.setTimeout(
            () =>
              setForcing({
                title: `Log out of ${counted(blocked.length, "account")} in use?`,
                danger: true,
                lines: blocked.map((item) => (
                  <>
                    <strong>{item.row.label}</strong>: {failure(item.error, "It is in use.")}
                  </>
                )),
                confirm: "Log out anyway",
                run: async () => {
                  const forced = await each(
                    blocked.map((item) => item.row),
                    "logout",
                    (row) => api<Account>(`/accounts/${row.id}/logout?force=true`, { method: "POST" }),
                  );
                  noteFailures(forced.failed, "Couldn't log out.");
                  return summary("Logged out", blocked.length, forced.done.length);
                },
              }),
            0,
          );
        }
        return summary(
          "Logged out",
          rows.length,
          done.length,
          blocked.length ? ` ${counted(blocked.length, "account")} in use asked again.` : "",
        );
      },
    });
  }

  function bulkDisable(rows: Account[]) {
    setForcing({
      title: `Turn off orders for ${counted(rows.length, "account")}?`,
      danger: true,
      lines: [
        <>
          <strong>{labels(rows)}</strong> stay logged in, but every order for them is refused until you enable them
          again. An account a running strategy or an open leg uses is refused and keeps its orders on.
        </>,
      ],
      confirm: `Turn off orders on ${counted(rows.length, "account")}`,
      run: async () => {
        const { done, failed } = await each(rows, "disable", (row) =>
          api<Account>(`/accounts/${row.id}/disable`, { method: "POST" }),
        );
        noteFailures(failed, "Couldn't turn off orders.");
        return summary("Turned off orders on", rows.length, done.length);
      },
    });
  }

  async function bulkEnable(rows: Account[]) {
    setBulkBusy(true);
    const { done, failed } = await each(rows, "enable", (row) =>
      api<Account>(`/accounts/${row.id}/enable`, { method: "POST" }),
    );
    for (const row of done) void refreshFunds(row.id);
    noteFailures(failed, "Couldn't enable.");
    setBulkBusy(false);
    showOutcome(summary("Turned on orders on", rows.length, done.length));
  }

  async function bulkLogin(rows: Account[]) {
    setBulkBusy(true);
    await loginMany(rows);
    setBulkBusy(false);
  }

  function bulkCheck(rows: Account[]) {
    for (const row of rows) actionsFor(row).checkSession();
  }

  function showOutcome(outcome: Outcome) {
    setBanner({ tone: outcome.failed ? "danger" : "success", text: outcome.text });
  }

  const bulkBar =
    chosen.length > 0 ? (
      <div className="bulk-bar bt-bulk" role="region" aria-label="Selected accounts" data-active>
        <div className="bulk-bar-line">
          <strong>{counted(chosen.length, "account")} selected</strong>
          {list && chosen.length < list.length && (
            <button
              type="button"
              className="link-button"
              onClick={() => setSelected(new Set(list.map((row) => row.id)))}
              disabled={bulkBusy}
            >
              Select all {list.length}
            </button>
          )}
          <button type="button" className="link-button" onClick={() => setSelected(new Set())} disabled={bulkBusy}>
            Clear
          </button>
          <div className="bulk-actions" role="group" aria-label="Actions for the selected accounts">
            <Button
              size="sm"
              disabled={bulkBusy || toLogIn.length === 0}
              busy={bulkBusy && loggingInAll}
              busyLabel="Logging in…"
              onClick={() => void bulkLogin(toLogIn)}
              title={toLogIn.length ? `Log in ${labels(toLogIn)}` : "Every selected account is logged in"}
            >
              Log in{toLogIn.length ? ` (${toLogIn.length})` : ""}
            </Button>
            <Button
              size="sm"
              disabled={bulkBusy || toCheck.length === 0}
              onClick={() => bulkCheck(toCheck)}
              title="Ask each broker whether the session still works"
            >
              Check session{toCheck.length ? ` (${toCheck.length})` : ""}
            </Button>
            <Button size="sm" disabled={bulkBusy || toLogOut.length === 0} onClick={() => bulkLogout(toLogOut)}>
              Log out{toLogOut.length ? ` (${toLogOut.length})` : ""}…
            </Button>
            {toEnable.length > 0 && (
              <Button size="sm" disabled={bulkBusy} onClick={() => void bulkEnable(toEnable)}>
                Turn on orders ({toEnable.length})
              </Button>
            )}
            <Button size="sm" disabled={bulkBusy || toDisable.length === 0} onClick={() => bulkDisable(toDisable)}>
              Turn off orders{toDisable.length ? ` (${toDisable.length})` : ""}…
            </Button>
            <Button
              size="sm"
              variant="danger"
              disabled={bulkBusy}
              onClick={() => setKillFor(chosen.map((row) => row.id))}
              title="Stop, or stop and square off, the strategies and legs on the selected accounts"
            >
              Kill switch…
            </Button>
          </div>
        </div>
      </div>
    ) : null;

  const status = instruments.status.data;
  const runningSources = status?.running ? status.running_sources : [];
  const waiting = (list ?? []).filter(
    (row) => !row.disabled && row.session.status !== "active" && !loginWay(row, brokerOf(row)).simulated,
  );
  const fundsAt = funds.data?.[0]?.fetched_at;
  const shownFunds = useShownFunds();
  const brokerList = brokers.data;
  const columns = useMemo<SortColumns<Account, BrokerColumn>>(
    () => ({
      account: (row) => row.label,
      session: (row) => sessionOrder(row, brokerList?.find((broker) => broker.id === row.broker)),
      available: (row) => (row.session.status === "active" ? fundsFigure(shownFunds(fundsById[row.id]), "available_margin") : null),
      used: (row) => (row.session.status === "active" ? fundsFigure(shownFunds(fundsById[row.id]), "used_margin") : null),
      instruments: (row) => {
        const source = status?.sources.find((item) => item.source === row.broker);
        return source?.last_success_at ? Date.parse(source.last_success_at) : null;
      },
    }),
    [brokerList, shownFunds, fundsById, status],
  );
  const table = useSort("brokers", columns);

  const actions =
    list && list.length > 0 ? (
      <span className="bt-actions">
        {waiting.length > 0 && (
          <Button
            onClick={loginAll}
            busy={loggingInAll}
            busyLabel="Logging in…"
            title="Logs in every account that isn't logged in"
          >
            Log in all ({waiting.length})
          </Button>
        )}
        <Button variant="primary" onClick={() => setQuery({ add: "1" })}>
          Add account
        </Button>
      </span>
    ) : undefined;
  const master = status?.sources.find((source) => source.role === "primary");

  return (
    <>
      <PageHeader title="Broker accounts" actions={actions} />
      {accounts.error && <Notice tone="danger">{accounts.error.message}</Notice>}
      {banner && (
        <div className="bt-callout bt-banner" data-tone={banner.tone} role="status">
          <p>{banner.text}</p>
          <button type="button" className="bt-dismiss" onClick={() => setBanner(null)} aria-label="Dismiss">
            ×
          </button>
        </div>
      )}
      {instruments.failure && <Notice tone="danger">{instruments.failure}</Notice>}
      {!instruments.running && <MasterListNotice master={master} onRetry={() => void instruments.start()} />}
      {(accounts.loading || brokers.loading) && !list && <Skeleton lines={4} />}
      {list?.length === 0 && (
        <EmptyState
          title="No broker accounts yet"
          action={
            <Button variant="primary" onClick={() => setQuery({ add: "1" })}>
              Add your first account
            </Button>
          }
        >
          Add a Zerodha Kite, Upstox, FYERS, Angel One, Delta or other account to log in, see funds and place a test
          order.
        </EmptyState>
      )}
      {bulkBar}
      {list && list.length > 0 && (
        <div className="bt-wrap">
          <div className="bt" role="table" aria-label="Broker accounts">
            <BrokerTableHead
              table={table}
              shown={list.length}
              selected={chosen.length}
              onSelectAll={(all) => setSelected(all ? new Set(list.map((row) => row.id)) : new Set())}
            />
            {table.apply(list).map((account) => (
              <BrokerRow
                key={account.id}
                account={account}
                broker={brokerOf(account)}
                funds={fundsById[account.id]}
                fundsLoading={funds.loading}
                source={status?.sources.find((source) => source.source === account.broker)}
                updating={runningSources.includes(account.broker)}
                busy={busy[account.id] ?? null}
                note={notes[account.id] ?? null}
                confirm={confirms[account.id] ?? null}
                actions={actionsFor(account)}
                selected={selected.has(account.id)}
                onSelect={() => pick(account.id)}
              />
            ))}
          </div>
          <p className="bt-foot">
            {funds.error ? (
              <span className="text-danger">{funds.error.message}</span>
            ) : fundsAt ? (
              <>Funds read from the brokers at {istClock(fundsAt)} IST.</>
            ) : (
              <>Reading funds…</>
            )}{" "}
            <button type="button" className="link-button" onClick={funds.reload} disabled={funds.loading}>
              {funds.loading ? "Refreshing…" : "Refresh"}
            </button>
          </p>
        </div>
      )}
      {adding && (
        <ConnDialog label="Connect a broker" size="sm" onClose={() => setQuery(null)}>
          <AddBroker
            initialBroker={params.get("broker") ?? undefined}
            existing={list ?? []}
            onAdded={upsert}
            onClose={() => setQuery(null)}
          />
        </ConnDialog>
      )}
      {openId !== null && !adding && (
        <ConnDialog label="Broker account" size="lg" onClose={() => setQuery(null)}>
          <AccountDetail
            key={openId}
            accountId={openId}
            connected={params.has("connected")}
            onChange={(account) => {
              const before = latest.current?.find((row) => row.id === account.id);
              upsert(account);
              if (before && before.session.status !== account.session.status) void refreshFunds(account.id);
            }}
            onDeleted={(account) => {
              const rows = (latest.current ?? []).filter((row) => row.id !== account.id);
              latest.current = rows;
              setAccounts(rows);
              setQuery(null);
              setBanner({ tone: "success", text: `Deleted ${account.label}.` });
            }}
          />
        </ConnDialog>
      )}
      {forcing && <ConfirmDialog spec={forcing} onClose={() => setForcing(null)} onDone={showOutcome} />}
      {killFor && <KillSwitchDialog initial={killFor} onClose={() => setKillFor(null)} />}
    </>
  );
}
