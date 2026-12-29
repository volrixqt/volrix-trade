"use client";

import { useEffect, useEffectEvent, useState } from "react";

import {
  ApiError,
  api,
  type Account,
  type AccountFunds,
  type Broker,
  type FundsRow,
  type ScheduledLoginStatus,
  type StaticIp,
} from "@/lib/api";
import { formatDate, formatDateTime, formatIstMoment, formatMoney } from "@/lib/format";
import { needsForce } from "@/lib/in-use";
import { useApi } from "@/lib/use-api";
import { useSort, type SortColumns } from "@/lib/use-sort";

import { AccountForm } from "./account-form";
import { AccountLeverageCard } from "./account-leverage";
import { SessionPill } from "./account-status";
import { BrokerMark } from "./broker-mark";
import { CopyIcon } from "./connect-broker";
import { ConfirmDialog, type ConfirmSpec } from "./dashboard-kit";
import { CodeLogin } from "./login-method";
import { staleFunds, useFunds, useShownFunds } from "./funds";
import { SortHeader } from "./sortable";
import { lastCheck, proxyTypeName, staticIpState } from "./static-ips";
import { TestOrderPanel } from "./test-order-panel";
import { Button, Notice, Skeleton, StatusPill, type Tone } from "./ui";

const SCHEDULED_STATUS: Record<ScheduledLoginStatus, { tone: Tone; label: string }> = {
  ok: { tone: "success", label: "Logged in" },
  skipped: { tone: "neutral", label: "Skipped" },
  failed: { tone: "danger", label: "Failed" },
  retrying: { tone: "warning", label: "Retrying" },
};

export function AccountDetail({
  accountId,
  connected = false,
  onChange,
  onDeleted,
}: {
  accountId: number;
  connected?: boolean;
  onChange: (account: Account) => void;
  onDeleted: (account: Account) => void;
}) {
  const account = useApi<Account>(`/accounts/${accountId}`);
  const brokers = useApi<Broker[]>("/brokers");
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<{ tone: "success" | "danger"; text: string } | null>(
    connected ? { tone: "success", text: "Logged in. The session is saved for today." } : null,
  );
  const notify = useEffectEvent((updated: Account) => onChange(updated));
  useEffect(() => {
    if (account.data) notify(account.data);
  }, [account.data]);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [forcing, setForcing] = useState<ConfirmSpec | null>(null);
  const [loginStarted, setLoginStarted] = useState(false);
  const [codeOpen, setCodeOpen] = useState<boolean | null>(null);
  const [pasted, setPasted] = useState("");
  const [pasteError, setPasteError] = useState<string | undefined>();

  if (account.error) {
    return (
      <div className="cd">
        <header className="cd-head">
          <h2>Broker account</h2>
        </header>
        <Notice tone="danger">{account.error.message}</Notice>
      </div>
    );
  }
  if (!account.data || !brokers.data) return <Skeleton lines={6} />;

  const current = account.data;
  const brokerName = current.broker_name;
  const active = current.session.status === "active";
  const brokerInfo = brokers.data.find((b) => b.id === current.broker);
  const redirectLogin = current.redirect_login;
  const codeLogin = current.code_login;
  const canAutoLogin = current.auto_login_enabled || !(redirectLogin || codeLogin);
  const simulated = brokerInfo?.simulated ?? false;
  const showCode = codeLogin && (codeOpen ?? (!active && !canAutoLogin));

  async function run(action: string, call: () => Promise<void>) {
    setBusy(action);
    setMessage(null);
    try {
      await call();
    } catch (error) {
      setMessage({ tone: "danger", text: error instanceof ApiError ? error.message : "Something went wrong." });
      account.reload();
    } finally {
      setBusy(null);
    }
  }

  const autoLogin = () =>
    run("auto", async () => {
      const updated = await api<Account>(`/accounts/${current.id}/login/auto`, { method: "POST" });
      account.setData(updated);
      setMessage({
        tone: "success",
        text: `Logged in to ${brokerName}${updated.client_id ? ` as ${updated.client_id}` : ""}.`,
      });
    });

  const manualLogin = () =>
    run("manual", async () => {
      const { url } = await api<{ url: string }>(`/accounts/${current.id}/login/manual`, { method: "POST" });
      const tab = window.open(url, "_blank");
      if (tab) {
        tab.opener = null;
        setLoginStarted(true);
      } else {
        window.location.assign(url);
      }
    });

  const finishPasted = () =>
    run("paste", async () => {
      setPasteError(undefined);
      try {
        const updated = await api<Account>(`/accounts/${current.id}/login/paste`, { body: { url: pasted } });
        account.setData(updated);
        setLoginStarted(false);
        setPasted("");
        setMessage({
          tone: "success",
          text: `Logged in to ${brokerName}${updated.client_id ? ` as ${updated.client_id}` : ""}.`,
        });
      } catch (error) {
        if (error instanceof ApiError && error.fields.url) setPasteError(error.fields.url);
        else throw error;
      }
    });

  const checkSession = () =>
    run("check", async () => {
      const updated = await api<Account>(`/accounts/${current.id}/session/check`, { method: "POST" });
      account.setData(updated);
      setMessage(
        updated.session.status === "active"
          ? { tone: "success", text: `${brokerName} accepted the session.` }
          : { tone: "danger", text: updated.last_error ?? "The session is no longer valid. Log in again." },
      );
    });

  const logout = () =>
    run("logout", async () => {
      const path = `/accounts/${current.id}/logout`;
      try {
        account.setData(await api<Account>(path, { method: "POST" }));
      } catch (error) {
        if (!needsForce(error)) throw error;
        setForcing({
          title: `Log out of ${current.label}?`,
          lines: [error.message],
          confirm: "Do it anyway",
          danger: true,
          run: async () => {
            account.setData(await api<Account>(`${path}?force=true`, { method: "POST" }));
            return { text: "Logged out." };
          },
        });
      }
    });

  const remove = () =>
    run("delete", async () => {
      await api(`/accounts/${current.id}`, { method: "DELETE" });
      onDeleted(current);
    });

  const checkStaticIp = (id: number) =>
    run("check-ip", async () => {
      const checked = await api<StaticIp>(`/static-ips/${id}/check`, { method: "POST" });
      account.reload();
      setMessage(
        checked.last_error
          ? { tone: "danger", text: checked.last_error }
          : { tone: "success", text: `“${checked.label}” works. ${brokerName} sees ${checked.exit_ip}.` },
      );
    });

  const route = current.static_ip;
  const exitIp = route ? route.exit_ip : current.server_ip;
  const routeState = route ? staticIpState(route) : null;
  const schedule = current.scheduled_login;
  const lastRun = schedule.last_status ? SCHEDULED_STATUS[schedule.last_status] : null;

  return (
    <div className="onboard cd cd-detail">
      <header className="cd-head">
        <BrokerMark broker={current.broker} size="lg" />
        <div className="cd-title">
          <h2>{current.label}</h2>
          <p>
            {brokerName}
            {current.client_id && <> · {current.client_id}</>}
            {current.user_name && <> · {current.user_name}</>}
          </p>
        </div>
        {!editing && (
          <div className="cd-actions">
            {confirmDelete ? (
              <>
                <Button size="sm" variant="ghost" onClick={() => setConfirmDelete(false)}>
                  Keep account
                </Button>
                <Button size="sm" variant="danger" onClick={remove} busy={busy === "delete"}>
                  Delete for good
                </Button>
              </>
            ) : (
              <>
                {current.broker !== "paper" && (
                  <Button size="sm" variant="ghost" onClick={() => setConfirmDelete(true)}>
                    Delete
                  </Button>
                )}
                <Button size="sm" onClick={() => setEditing(true)}>
                  Edit details
                </Button>
              </>
            )}
          </div>
        )}
      </header>

      {confirmDelete && (
        <p className="connect-help text-warning">
          {`Deleting removes this account and its saved credentials from Volrix. Nothing changes at ${brokerName}.`}
        </p>
      )}
      {current.disabled && (
        <p className="connect-help text-warning">
          Orders are off: this account stays logged in but places no orders. Enable it from its ⋯ menu.
        </p>
      )}
      {message && (
        <p className={`connect-help ${message.tone === "danger" ? "text-danger" : "text-success"}`}>{message.text}</p>
      )}

      {editing ? (
        <AccountForm
          brokers={brokers.data}
          account={current}
          onSaved={(saved) => {
            account.setData(saved);
            setEditing(false);
            setMessage({ tone: "success", text: "Saved." });
          }}
          onCancel={() => setEditing(false)}
        />
      ) : (
        <>
          <section className="connect-section" aria-labelledby="cd-session">
            <div className="connect-head">
              <h3 id="cd-session" className="connect-title">
                Session
              </h3>
              <SessionPill account={current} />
            </div>
            <p className="connect-help">
              {simulated
                ? "Always logged in. The Paper broker needs no login."
                : active
                  ? `Logged in until ${formatDateTime(current.session.expires_at)}. Brokers end API sessions every day.`
                  : current.session.status === "expired"
                    ? "The session has expired. Log in again for today."
                    : `Log in to ${brokerName} to trade from this account today.`}
            </p>
            {current.credentials_error && <p className="field-error">{current.credentials_error}</p>}
            {current.last_error && (
              <p className={active ? "connect-help text-warning" : "field-error"}>
                {active ? "Logged in with a warning: " : "Last login failed: "}
                {current.last_error}
              </p>
            )}
            {!simulated && (
              <div className="cd-buttons">
                {canAutoLogin && (
                  <Button
                    size="sm"
                    variant={active ? "secondary" : "primary"}
                    onClick={autoLogin}
                    busy={busy === "auto"}
                    busyLabel="Logging in…"
                    disabled={busy !== null}
                  >
                    {active ? "Log in again" : "Log in automatically"}
                  </Button>
                )}
                {redirectLogin && (
                  <Button
                    size="sm"
                    variant={active || canAutoLogin ? "secondary" : "primary"}
                    onClick={manualLogin}
                    busy={busy === "manual"}
                    busyLabel={`Opening ${brokerName}…`}
                    disabled={busy !== null}
                  >
                    Log in on {brokerName} ↗
                  </Button>
                )}
                {codeLogin && !showCode && (
                  <Button
                    size="sm"
                    variant={active || canAutoLogin ? "secondary" : "primary"}
                    onClick={() => setCodeOpen(true)}
                    disabled={busy !== null}
                  >
                    Log in with a code
                  </Button>
                )}
                {active && (
                  <>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={checkSession}
                      busy={busy === "check"}
                      busyLabel="Checking…"
                      disabled={busy !== null}
                    >
                      Check session
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={logout}
                      busy={busy === "logout"}
                      disabled={busy !== null}
                    >
                      Log out
                    </Button>
                  </>
                )}
              </div>
            )}
            {showCode && (
              <CodeLogin
                account={current}
                onDone={(updated) => {
                  account.setData(updated);
                  setCodeOpen(null);
                  setMessage({
                    tone: "success",
                    text: `Logged in to ${brokerName}${updated.client_id ? ` as ${updated.client_id}` : ""}.`,
                  });
                }}
              />
            )}
            {loginStarted && (
              <div className="account-row-note account-row-waiting">
                <p className="field-hint" aria-live="polite">
                  <span className="spinner" aria-hidden="true" /> Finish logging in on the {brokerName} tab.
                </p>
                <div className="account-paste">
                  <label htmlFor="pasted-login" className="visually-hidden">
                    Address the {brokerName} tab ended on
                  </label>
                  <input
                    id="pasted-login"
                    placeholder={`Didn't come back? Paste the address the ${brokerName} tab ended on`}
                    autoComplete="off"
                    spellCheck={false}
                    value={pasted}
                    onChange={(event) => setPasted(event.target.value)}
                    aria-invalid={pasteError ? true : undefined}
                  />
                  <Button
                    size="sm"
                    onClick={finishPasted}
                    busy={busy === "paste"}
                    busyLabel="Finishing…"
                    disabled={!pasted.trim() || busy !== null}
                  >
                    Finish
                  </Button>
                </div>
                {pasteError && <p className="field-error">{pasteError}</p>}
              </div>
            )}
            {!simulated && (
              <p className="connect-help">
                {current.auto_login_enabled ? (
                  <>
                    Automatic login at {current.auto_login_time} IST on trading days
                    {schedule.next_run && <> · next {formatIstMoment(schedule.next_run)}</>}
                    {lastRun && (
                      <>
                        {" "}
                        · last {schedule.last_at
                          ? formatIstMoment(schedule.last_at)
                          : formatDate(schedule.last_date)}:{" "}
                        <span className={lastRun.tone === "danger" ? "text-danger" : undefined}>
                          {lastRun.label.toLowerCase()}
                        </span>
                      </>
                    )}
                  </>
                ) : redirectLogin || codeLogin ? (
                  "Automatic login is off. Turn it on in Edit details."
                ) : (
                  "Daily login is off. Turn it on in Edit details."
                )}
                {" · "}Last login {formatDateTime(current.session.last_login_at)}
              </p>
            )}
            {lastRun && schedule.last_message && <p className="field-hint">{schedule.last_message}</p>}
          </section>

          {simulated ? (
            <section className="connect-section" aria-labelledby="cd-fills">
              <h3 id="cd-fills" className="connect-title">
                How orders fill
              </h3>
              <ul className="plain-list conn-paper-rules connect-help">
                <li>
                  Orders go through the engine as at any broker: checks, freeze slicing, rate limits and order-book
                  polling. Nothing reaches an exchange.
                </li>
                <li>
                  Prices come from Volrix&apos;s own streamed market data. Only instruments in a running data stream can
                  trade; orders for anything else are rejected.
                </li>
                <li>
                  Market and triggered stop-market orders fill at the last price. Limit orders fill at their price once
                  the last price reaches it, or at the last price if that is already better when they arrive.
                </li>
                <li>
                  Orders are accepted only while the market calendar says the segment is open. After-market orders wait
                  for the next session, IOC orders that can&apos;t fill at once are cancelled, and DAY orders still open
                  at the close expire.
                </li>
              </ul>
            </section>
          ) : (
            <section className="connect-section" aria-labelledby="cd-ip">
              <div className="connect-head">
                <h3 id="cd-ip" className="connect-title">
                  Static IP
                </h3>
                {route && (
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => checkStaticIp(route.id)}
                    busy={busy === "check-ip"}
                    busyLabel="Checking…"
                    disabled={busy !== null}
                  >
                    Check static IP
                  </Button>
                )}
              </div>
              <div className="ip-list ip-list-manage">
                <div className="ip-row">
                  <span className="ip-name">
                    {route ? route.label : "This server"}
                    <span className={route ? "ip-meta mono" : "ip-meta"}>
                      {route ? `${proxyTypeName(route.type)} · ${route.host}:${route.port}` : "Detected automatically"}
                    </span>
                  </span>
                  <span className="ip-address">
                    <span className="mono">{exitIp ?? "—"}</span>
                    {exitIp && <CopyIcon value={exitIp} label={`Copy ${exitIp}`} />}
                  </span>
                  <span className="ip-status">
                    {routeState && <StatusPill tone={routeState.tone}>{routeState.label}</StatusPill>}
                  </span>
                </div>
              </div>
              {route?.last_error && <p className="field-error">{route.last_error}</p>}
              <p className="connect-help">
                {exitIp ? (
                  <>
                    Register <span className="mono">{exitIp}</span> as the static IP in your {brokerName} API app;{" "}
                    {brokerName} rejects orders from any other IP.
                  </>
                ) : route ? (
                  "The exit IP isn't known yet: check the static IP."
                ) : (
                  "This server's IP wasn't detected."
                )}
                {route && <> {lastCheck(route)}.</>} Change it in Edit details.
              </p>
            </section>
          )}

          {!simulated && active && <FundsSection accountId={current.id} onSessionLost={account.reload} />}

          {current.broker === "delta" && active && (
            <section className="connect-section cd-flat">
              <AccountLeverageCard accountId={current.id} onSessionLost={account.reload} />
            </section>
          )}

          {brokerInfo?.test_orders !== false && (
            <TestOrderPanel
              account={current}
              defaultSymbol={brokerInfo?.default_test_symbol ?? "IDEA"}
              onSessionLost={account.reload}
            />
          )}
        </>
      )}
      {forcing && <ConfirmDialog spec={forcing} onClose={() => setForcing(null)} onDone={() => undefined} />}
    </div>
  );
}

const FUND_COLUMNS: SortColumns<FundsRow> = {
  segment: (row) => row.segment,
  available: (row) => toNumber(row.available_margin),
  used: (row) => toNumber(row.used_margin),
  cash: (row) => toNumber(row.cash),
  collateral: (row) => toNumber(row.collateral),
};

function toNumber(value: string | number | null | undefined): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function FundsSection({ accountId, onSessionLost }: { accountId: number; onSessionLost: () => void }) {
  const funds = useFunds<AccountFunds>(`/accounts/${accountId}/funds`);
  const data = useShownFunds()(funds.data);
  const converted = data !== funds.data;
  const stale = staleFunds(data);
  const expired = funds.data?.state === "expired";
  const lost = useEffectEvent(() => onSessionLost());
  useEffect(() => {
    if (expired) lost();
  }, [expired]);
  const table = useSort("account-detail.funds", FUND_COLUMNS);
  const rows = table.apply(data?.rows ?? []);
  return (
    <section className="connect-section" aria-labelledby="cd-funds">
      <div className="connect-head">
        <h3 id="cd-funds" className="connect-title">
          Funds
        </h3>
        <Button size="sm" variant="ghost" onClick={funds.reload} busy={funds.loading} busyLabel="Reading…">
          Refresh
        </Button>
      </div>
      {funds.error && <p className="field-error">{funds.error.message}</p>}
      {!funds.data && funds.loading && <Skeleton lines={2} />}
      {data && rows.length === 0 && (
        <p className="connect-help">{data.error ?? data.note ?? "No balances reported."}</p>
      )}
      {rows.length > 0 && (
        <div className="ip-list cd-funds" role="table" aria-label="Funds" data-stale={stale ? true : undefined} title={stale?.title}>
          <div className="cd-fund cd-fund-head" role="row">
            <SortHeader table={table} column="segment" as="span">Segment</SortHeader>
            <SortHeader table={table} column="available" as="span" end>Available</SortHeader>
            <SortHeader table={table} column="used" as="span" end>Used</SortHeader>
            <SortHeader table={table} column="cash" as="span" end>Cash</SortHeader>
            <SortHeader table={table} column="collateral" as="span" end>Collateral</SortHeader>
          </div>
          {rows.map((row) => (
            <div key={row.segment} className="cd-fund" role="row">
              <span role="cell">{row.segment}</span>
              <strong role="cell">{formatMoney(row.available_margin, row.currency)}</strong>
              <span role="cell">{formatMoney(row.used_margin, row.currency)}</span>
              <span role="cell">{formatMoney(row.cash, row.currency)}</span>
              <span role="cell">{formatMoney(row.collateral, row.currency)}</span>
            </div>
          ))}
        </div>
      )}
      {data && stale && data.read_at && (
        <p className="field-hint">
          Last read from {data.broker_name} at {formatDateTime(data.read_at)}. Reading it now failed: {data.error ?? "no answer"}
          {converted && ` ${data.note}`}
        </p>
      )}
      {data && !stale && (
        <p className="field-hint">
          Read from {data.broker_name} at {formatDateTime(data.fetched_at)}.
          {converted && ` ${data.note} Change it in Settings → General.`}
        </p>
      )}
    </section>
  );
}
