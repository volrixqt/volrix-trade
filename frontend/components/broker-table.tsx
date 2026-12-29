"use client";

import type { ReactNode } from "react";

import type { Account, AccountFunds, Broker, FundsRow, InstrumentSourceStatus } from "@/lib/api";
import { formatCount, formatDateTime, formatIstMoment, formatMoney } from "@/lib/format";
import type { SortTable } from "@/lib/use-sort";

import { BrokerMark } from "./broker-mark";
import { CopyIcon } from "./connect-broker";
import { fundsProblem, hasFunds, staleFunds, useShownFunds } from "./funds";
import { useMtm } from "./mtm-dialog";
import { SortButton, SortHeader } from "./sortable";
import { ActionMenu, type MenuItem } from "./strategy-menu";
import { Button, StatusPill, type Tone } from "./ui";

export type RowNote = {
  tone: "success" | "danger" | "info" | "warning";
  text: string;
  fallback?: boolean;
  paste?: boolean;
};
export type RowConfirm = "delete" | "disable";
export type RowBusy = "login" | "auto" | "manual" | "check" | "logout" | "disable" | "enable" | "delete";

const clock = new Intl.DateTimeFormat("en-GB", {
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
  timeZone: "Asia/Kolkata",
});
const shortDay = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });

export function istClock(value: string | null | undefined) {
  return value ? clock.format(new Date(value)) : "—";
}

function dayOf(value: string | null | undefined) {
  return value ? shortDay.format(new Date(`${value}T00:00:00Z`)) : "—";
}

function until(value: string | null) {
  const moment = formatIstMoment(value);
  return /^(Today|Tomorrow|Yesterday) /.test(moment) ? moment[0].toLowerCase() + moment.slice(1) : moment;
}

export type LoginWay = { auto: boolean; redirect: boolean; code: boolean; simulated: boolean };

export function loginWay(account: Account, broker: Broker | undefined): LoginWay {
  const simulated = broker?.simulated ?? false;
  const redirect = !simulated && account.redirect_login;
  const code = !simulated && account.code_login;
  return { simulated, redirect, code, auto: !simulated && (account.auto_login_enabled || !(redirect || code)) };
}

export type RowActions = {
  openDetail: () => void;
  login: () => void;
  loginAuto: () => void;
  loginRedirect: () => void;
  checkSession: () => void;
  logout: () => void;
  enable: () => void;
  ask: (confirm: RowConfirm | null) => void;
  confirm: () => void;
  updateInstruments: () => void;
  dismiss: () => void;
};

function sessionText(account: Account, way: LoginWay): { tone: Tone; label: string; meta: string; title?: string } {
  const method = way.simulated
    ? "Simulated"
    : account.auto_login_enabled
      ? `Auto ${account.auto_login_time}`
      : way.redirect
        ? "Broker page"
        : way.code
          ? "Code"
          : "API key";
  switch (account.session.status) {
    case "active":
      return {
        tone: "success",
        label: "Logged in",
        meta: method,
        title: way.simulated ? undefined : `Session until ${until(account.session.expires_at)}`,
      };
    case "expired":
      return { tone: "warning", label: "Expired", meta: method };
    default:
      return account.last_error
        ? { tone: "danger", label: "Login failed", meta: method, title: account.last_error }
        : { tone: "neutral", label: "Logged out", meta: method };
  }
}

const SESSION_ORDER: Record<string, number> = { "Logged in": 0, Expired: 1, "Login failed": 2, "Logged out": 3 };

export function sessionOrder(account: Account, broker: Broker | undefined): number {
  return SESSION_ORDER[sessionText(account, loginWay(account, broker)).label] ?? 4;
}

export function fundsFigure(funds: AccountFunds | undefined, field: "available_margin" | "used_margin"): number | null {
  const value = hasFunds(funds) ? funds?.rows[0]?.[field] : null;
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function MobileLabel({ children }: { children: string }) {
  return (
    <span className="bt-label" aria-hidden="true">
      {children}
    </span>
  );
}

function money(row: FundsRow, value: string | null, labelled: boolean, strong: boolean) {
  return (
    <>
      {labelled && <span className="bt-seg">{row.segment}</span>}
      {strong ? <strong>{formatMoney(value, row.currency)}</strong> : formatMoney(value, row.currency)}
    </>
  );
}

function FundsCell({
  account,
  funds: answer,
  loading,
  field,
}: {
  account: Account;
  funds?: AccountFunds;
  loading: boolean;
  field: "available_margin" | "used_margin";
}) {
  const funds = useShownFunds()(answer);
  const stale = staleFunds(funds);
  const available = field === "available_margin";
  let line: ReactNode = <span className="muted">—</span>;
  let sub: ReactNode = null;
  let title: string | undefined;
  if (account.session.status !== "active") {
    line = <span className="muted">—</span>;
  } else if (!funds) {
    if (loading) line = <span className="bt-shimmer" aria-label="Loading" />;
  } else if (funds.state === "error" && !stale) {
    if (available) {
      line = <span className="text-danger">Couldn&apos;t read</span>;
      title = fundsProblem(funds) ?? undefined;
    }
  } else if (funds.rows.length === 0) {
    if (available && funds.state === "ok") line = <span className="muted">None</span>;
  } else {
    const many = funds.rows.length > 1;
    const [first, second] = funds.rows;
    line = money(first, first[field], many, available);
    if (second) {
      const more = funds.rows.length - 2;
      sub = (
        <>
          {money(second, second[field], true, false)}
          {more > 0 && <span className="bt-seg"> +{more}</span>}
        </>
      );
    }
    if (many) {
      title = funds.rows.map((row) => `${row.segment}: ${formatMoney(row[field], row.currency)}`).join("\n");
    } else if (funds !== answer) {
      title = funds.note ?? undefined;
    }
    if (stale) {
      if (available && !second) sub = <span className="bt-seg">{stale.asOf}</span>;
      title = [stale.title, title].filter(Boolean).join("\n");
    }
  }
  return (
    <div
      className={`bt-cell num ${available ? "bt-avail" : "bt-used"}`}
      role="cell"
      title={title}
      data-stale={stale ? true : undefined}
    >
      <MobileLabel>{available ? "Available" : "Used"}</MobileLabel>
      <span className="bt-line">{line}</span>
      {sub && <span className="bt-sub">{sub}</span>}
    </div>
  );
}

function instrumentState(source: InstrumentSourceStatus | undefined, updating: boolean) {
  if (!source) return null;
  const title = [
    `${source.name} instrument list`,
    source.row_count !== null ? `${formatCount(source.row_count)} instruments` : null,
    source.last_success_at ? `downloaded ${formatDateTime(source.last_success_at)}` : null,
    source.new_count !== null
      ? `+${formatCount(source.new_count)} new, ${formatCount(source.expired_count)} expired`
      : null,
    source.last_error,
  ]
    .filter(Boolean)
    .join(" · ");
  if (updating) return { tone: "info", text: "Updating…", title };
  if (source.last_error) return { tone: "danger", text: "Failed", title };
  if (source.up_to_date) return { tone: "success", text: istClock(source.last_success_at), title };
  if (source.last_success_at) return { tone: "warning", text: dayOf(source.files_date), title };
  return { tone: "neutral", text: "Not yet", title };
}

export function BrokerRow({
  account,
  broker,
  funds,
  fundsLoading,
  source,
  updating,
  busy,
  note,
  confirm,
  actions,
  selected,
  onSelect,
}: {
  account: Account;
  broker: Broker | undefined;
  funds?: AccountFunds;
  fundsLoading: boolean;
  source?: InstrumentSourceStatus;
  updating: boolean;
  busy: RowBusy | null;
  note: RowNote | null;
  confirm: RowConfirm | null;
  actions: RowActions;
  selected: boolean;
  onSelect: () => void;
}) {
  const way = loginWay(account, broker);
  const session = sessionText(account, way);
  const ip = way.simulated ? null : (account.static_ip?.exit_ip ?? account.server_ip);
  const active = account.session.status === "active";
  const instruments = instrumentState(source, updating);
  const working = busy !== null;
  const brokerName = account.broker_name;
  const showMtm = useMtm();

  const items: MenuItem[] = [
    { label: "Details and settings", onSelect: actions.openDetail },
    {
      label: "MTM chart",
      onSelect: () => showMtm({ specs: [{ kind: "account", accountId: account.id }], mode: way.simulated ? "paper" : "live" }),
    },
    {
      label: active ? "Log in again automatically" : "Log in automatically",
      onSelect: actions.loginAuto,
      hidden: !way.auto,
      disabled: working,
    },
    {
      label: `Log in on ${brokerName}'s page`,
      onSelect: actions.loginRedirect,
      hidden: !way.redirect,
      disabled: working,
    },
    { label: "Log in with a code", onSelect: actions.openDetail, hidden: !way.code, disabled: working },
    { label: "Check session", onSelect: actions.checkSession, hidden: !active, disabled: working },
    { label: "Log out", onSelect: actions.logout, hidden: !active || way.simulated, disabled: working },
    {
      label: updating ? "Updating instruments…" : "Update instruments",
      onSelect: actions.updateInstruments,
      hidden: !source,
      disabled: updating,
    },
    account.disabled
      ? { label: "Enable orders", onSelect: actions.enable, disabled: working }
      : { label: "Disable orders", onSelect: () => actions.ask("disable"), disabled: working, hidden: account.broker === "paper" },
    {
      label: "Delete account",
      onSelect: () => actions.ask("delete"),
      danger: true,
      disabled: working,
      hidden: account.broker === "paper",
    },
  ];

  let primary: ReactNode = null;
  if (!active && !way.simulated) {
    const logging = busy === "login" || busy === "auto" || busy === "manual";
    primary = (
      <Button
        size="sm"
        variant="primary"
        onClick={actions.login}
        busy={logging}
        busyLabel="Logging in…"
        disabled={working}
        title={
          way.auto
            ? "Logs in automatically with the saved details"
            : way.code
              ? "Asks for your password and a verification code"
              : `Opens ${brokerName}'s login page`
        }
      >
        Log in
      </Button>
    );
  } else if (account.disabled) {
    primary = (
      <Button
        size="sm"
        onClick={actions.enable}
        busy={busy === "enable"}
        busyLabel="Enabling…"
        disabled={working}
        title="Lets this account place orders again"
      >
        Enable
      </Button>
    );
  }

  return (
    <div className="bt-row" role="row" data-selected={selected || undefined}>
      <div className="bt-cell bt-account" role="cell">
        <input
          type="checkbox"
          className="bulk-check bt-check"
          checked={selected}
          onChange={onSelect}
          aria-label={`Select ${account.label}`}
        />
        <BrokerMark broker={account.broker} />
        <span className="bt-account-text">
          <span className="bt-line">
            <button type="button" className="bt-title" onClick={actions.openDetail}>
              {account.label}
            </button>
            {account.disabled && (
              <span className="bt-tag" title="Logged in as usual, but places no orders until you enable it">
                Orders off
              </span>
            )}
          </span>
          <span className="bt-sub bt-sub-ip">
            <span className="bt-sub-text">
              {brokerName}
              {account.client_id && <> · {account.client_id}</>}
            </span>
            {ip && (
              <span className="bt-ip" title={account.static_ip ? `Via ${account.static_ip.label}` : "This server"}>
                <span className="mono">{ip}</span>
                <CopyIcon value={ip} label={`Copy ${ip}`} />
              </span>
            )}
          </span>
        </span>
      </div>
      <div className="bt-cell bt-session" role="cell">
        <span className="bt-line" title={session.title}>
          <StatusPill tone={session.tone}>{session.label}</StatusPill>
        </span>
        <span className="bt-sub">{session.meta}</span>
      </div>
      <FundsCell account={account} funds={funds} loading={fundsLoading} field="available_margin" />
      <FundsCell account={account} funds={funds} loading={fundsLoading} field="used_margin" />
      <div className="bt-cell bt-instr" role="cell">
        <MobileLabel>Instruments</MobileLabel>
        <span className="bt-line">
          {instruments ? (
            <>
              <span className="bt-instr-state" data-tone={instruments.tone} title={instruments.title}>
                <span className="bt-dot" aria-hidden="true" />
                {instruments.text}
              </span>
              {(instruments.tone === "danger" || instruments.tone === "warning") && (
                <button
                  type="button"
                  className="bt-instr-retry"
                  onClick={actions.updateInstruments}
                  title={`Download ${brokerName}'s instrument list again`}
                >
                  Update
                </button>
              )}
            </>
          ) : (
            <span className="muted">—</span>
          )}
        </span>
      </div>
      <div className="bt-cell bt-primary" role="cell">
        {primary && <span className="bt-line">{primary}</span>}
      </div>
      <div className="bt-cell bt-menu" role="cell">
        <span className="bt-line">
          <ActionMenu label={`Actions for ${account.label}`} items={items} />
        </span>
      </div>
      {confirm && (
        <div className="bt-extra" role="cell">
          <div className="bt-callout" data-tone="danger">
            <p>
              {confirm === "delete" ? (
                <>
                  Delete <strong>{account.label}</strong>? Its saved login details, session and test orders are removed.
                  This can&apos;t be undone.
                </>
              ) : (
                <>
                  Turn off orders for <strong>{account.label}</strong>? It stays logged in, but every order for it is
                  refused until you enable it again.
                </>
              )}
            </p>
            <span className="bt-callout-actions">
              <Button size="sm" variant="ghost" onClick={() => actions.ask(null)} disabled={working}>
                Keep
              </Button>
              <Button
                size="sm"
                variant="danger"
                onClick={actions.confirm}
                busy={busy === "delete" || busy === "disable"}
                busyLabel={confirm === "delete" ? "Deleting…" : "Turning off…"}
              >
                {confirm === "delete" ? "Delete" : "Turn off orders"}
              </Button>
            </span>
          </div>
        </div>
      )}
      {!confirm && note && (
        <div className="bt-extra" role="cell">
          <div className="bt-callout" data-tone={note.tone} role={note.tone === "danger" ? "alert" : "status"}>
            <p>{note.text}</p>
            <span className="bt-callout-actions">
              {note.fallback && way.redirect && (
                <Button size="sm" onClick={actions.loginRedirect} disabled={working}>
                  Log in on {brokerName}&apos;s page
                </Button>
              )}
              {note.paste && (
                <Button size="sm" variant="ghost" onClick={actions.openDetail}>
                  Paste the address instead
                </Button>
              )}
              <button type="button" className="bt-dismiss" onClick={actions.dismiss} aria-label="Dismiss">
                ×
              </button>
            </span>
          </div>
        </div>
      )}
    </div>
  );
}

export type BrokerColumn = "account" | "session" | "available" | "used" | "instruments";

export function BrokerTableHead({
  table,
  shown,
  selected,
  onSelectAll,
}: {
  table: SortTable<Account, BrokerColumn>;
  shown: number;
  selected: number;
  onSelectAll: (all: boolean) => void;
}) {
  const all = shown > 0 && selected === shown;
  const dir = table.sort?.key === "account" ? table.sort.dir : null;
  return (
    <div className="bt-row bt-head" role="row">
      <span
        className="bt-cell bt-head-account"
        role="columnheader"
        aria-sort={dir === "asc" ? "ascending" : dir === "desc" ? "descending" : undefined}
      >
        <input
          type="checkbox"
          className="bulk-check bt-check"
          checked={all}
          disabled={shown === 0}
          ref={(node) => {
            if (node) node.indeterminate = selected > 0 && !all;
          }}
          onChange={() => onSelectAll(!all)}
          aria-label={all ? "Clear the selection" : `Select all ${shown} accounts`}
        />
        <SortButton table={table} column="account">
          Account
        </SortButton>
      </span>
      <SortHeader table={table} column="session" as="span" className="bt-cell">
        Session
      </SortHeader>
      <SortHeader table={table} column="available" as="span" className="bt-cell num" end>
        Available
      </SortHeader>
      <SortHeader table={table} column="used" as="span" className="bt-cell num bt-used" end>
        Used
      </SortHeader>
      <SortHeader table={table} column="instruments" as="span" className="bt-cell" title="Last instrument list download">
        Instruments
      </SortHeader>
      <span className="bt-cell" role="columnheader">
        <span className="visually-hidden">Log in</span>
      </span>
      <span className="bt-cell" role="columnheader">
        <span className="visually-hidden">Actions</span>
      </span>
    </div>
  );
}
