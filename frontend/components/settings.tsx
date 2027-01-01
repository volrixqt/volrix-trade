"use client";

import { usePathname, useSearchParams } from "next/navigation";
import {
  useEffect,
  useRef,
  useState,
  type ComponentType,
  type FormEvent,
  type KeyboardEvent,
  type MouseEvent,
  type ReactNode,
} from "react";

import {
  ApiError,
  api,
  toApiError,
  type TelegramChat,
  type TelegramControl,
  type TelegramSettings,
  type UpdateLevel,
} from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { FormAlert } from "./form-alert";
import { rateText, saveFundsCurrency, useFundsSettings, type FundsCurrency } from "./funds";
import {
  ActivityIcon,
  CalendarIcon,
  ChevronIcon,
  ClockIcon,
  CloseIcon,
  SearchIcon,
  SendIcon,
  SettingsIcon,
  ShieldIcon,
  GlobeIcon,
  LinkIcon,
  ListIcon,
  PnlIcon,
  PositionsIcon,
  StackIcon,
  UserIcon,
  VolrixIcon,
} from "./icons";
import { InstrumentsPanel } from "./instrument-search";
import { DomainCard } from "./settings-domain";
import { MarketHoursCard } from "./settings-hours";
import { LimitsCard } from "./settings-limits";
import { MarketDataCard } from "./settings-market-data";
import { PositionCheckCard } from "./settings-position-check";
import { SchedulesCard } from "./settings-schedules";
import { SecurityPanel } from "./settings-security";
import { UsageCard } from "./settings-usage";
import { TextField } from "./text-field";
import { StaticIps } from "./static-ips";
import { THEME_CHOICES, useTheme } from "./theme-toggle";
import { Button, Card, Notice, Skeleton, StatusPill, Switch, type Tone } from "./ui";
import { LEVELS } from "./updates";
import { VolrixCard } from "./volrix-accounts";

export type SettingsTab =
  | "general"
  | "account"
  | "security"
  | "telegram"
  | "volrix-accounts"
  | "static-ips"
  | "domain"
  | "instruments"
  | "market-data"
  | "limits"
  | "position-check"
  | "schedules"
  | "market-hours"
  | "usage";

const PARAM = "settings";

const TABS: { id: SettingsTab; label: string; icon: ComponentType<{ size?: number }> }[] = [
  { id: "general", label: "General", icon: SettingsIcon },
  { id: "account", label: "Account", icon: UserIcon },
  { id: "security", label: "Security", icon: ShieldIcon },
  { id: "telegram", label: "Telegram", icon: SendIcon },
  { id: "volrix-accounts", label: "Volrix accounts", icon: VolrixIcon },
  { id: "static-ips", label: "Static IPs", icon: GlobeIcon },
  { id: "domain", label: "Domain", icon: LinkIcon },
  { id: "instruments", label: "Instruments", icon: ListIcon },
  { id: "market-data", label: "Market data", icon: ActivityIcon },
  { id: "limits", label: "Lot sizes & freeze limits", icon: StackIcon },
  { id: "position-check", label: "Position check", icon: PositionsIcon },
  { id: "schedules", label: "Schedules", icon: ClockIcon },
  { id: "market-hours", label: "Market hours", icon: CalendarIcon },
  { id: "usage", label: "Usage statistics", icon: PnlIcon },
];

type Entry = { tab: SettingsTab; label: string; detail: string; keywords?: string; target?: string };

const ENTRIES: Entry[] = [
  { tab: "general", label: "Theme", detail: "Light, dark or follow the system", keywords: "appearance colour color mode", target: "settings-theme" },
  { tab: "general", label: "Delta Exchange amounts", detail: "Show them in rupees or dollars", keywords: "delta usd inr rupees dollars currency funds margin balance rate limits max loss target", target: "settings-delta-currency" },
  { tab: "account", label: "Signed-in account", detail: "The email you sign in with", keywords: "email user login profile", target: "settings-account" },
  { tab: "account", label: "Change password", detail: "Set a new sign-in password", keywords: "password security login reset", target: "account-current-password" },
  { tab: "security", label: "Two-factor sign-in", detail: "Ask for an authenticator code after the password", keywords: "2fa mfa totp otp authenticator google microsoft authy code security login two factor", target: "settings-two-factor" },
  { tab: "security", label: "Recovery codes", detail: "One-time codes for when you lose your phone", keywords: "2fa backup codes lost phone", target: "settings-two-factor" },
  { tab: "security", label: "Signed-in sessions", detail: "See and sign out browsers signed in to Volrix", keywords: "sessions devices browsers logout sign out revoke active login security", target: "settings-sessions" },
  { tab: "static-ips", label: "Static IPs", detail: "Proxies that give broker calls a fixed public IP", keywords: "proxy ip whitelist sebi static fixed exit" },
  { tab: "static-ips", label: "Add static IP", detail: "Add a proxy for broker calls", keywords: "proxy ip new" },
  { tab: "domain", label: "Domain", detail: "Open the app at your own domain over HTTPS", keywords: "caddy https ssl tls certificate letsencrypt subdomain dns url address remote public web", target: "domain-name" },
  { tab: "domain", label: "Check the domain", detail: "Caddy, DNS and certificate", keywords: "caddy https dns certificate status" },
  { tab: "limits", label: "Lot sizes", detail: "Contract lot size per underlying", keywords: "lot size quantity contract nifty banknifty sensex" },
  { tab: "limits", label: "Freeze limits", detail: "Largest order per underlying before it is split", keywords: "freeze quantity max order slice slicing limit", target: "limits-search" },
  { tab: "telegram", label: "Bot token", detail: "The token @BotFather gives you", keywords: "botfather notifications alerts", target: "telegram-bot-token" },
  { tab: "telegram", label: "Chat ID", detail: "The chat that receives updates", keywords: "find my chat notifications", target: "telegram-chat-id" },
  { tab: "telegram", label: "Alert levels", detail: "Which update levels are sent", keywords: "minimum level warning error critical info notifications alerts", target: "telegram-levels" },
  { tab: "telegram", label: "Send updates to Telegram", detail: "Pause or resume delivery", keywords: "enable disable notifications alerts", target: "telegram-enabled" },
  { tab: "telegram", label: "Send test message", detail: "Check the bot and chat", keywords: "test notifications" },
  { tab: "telegram", label: "Control from Telegram", detail: "Commands like /status, /stop and /kill", keywords: "bot commands remote control kill switch", target: "telegram-control" },
  { tab: "telegram", label: "Who can give commands", detail: "Telegram user IDs allowed in a group", keywords: "bot users allowed group", target: "telegram-control-users" },
  { tab: "volrix-accounts", label: "Connect a Volrix account", detail: "Import strategies from volrix.ai", keywords: "import strategies reconnect oauth link" },
  { tab: "instruments", label: "Search instruments", detail: "Any contract and its symbol at each broker", keywords: "instrument symbol token lookup contract master list", target: "instrument-query" },
  { tab: "instruments", label: "Browse option chains", detail: "Expiries and strikes per underlying", keywords: "instrument chain expiry strike options" },
  { tab: "instruments", label: "Update instrument lists", detail: "Download today's lists now", keywords: "instrument master refresh download update", target: "instruments-update" },
  { tab: "market-data", label: "Stream open interest", detail: "Open interest in ticks and candles", keywords: "oi stream", target: "md-open-interest" },
  { tab: "market-data", label: "Calculate Greeks", detail: "IV, delta, gamma, theta and vega", keywords: "iv implied volatility options", target: "md-greeks" },
  { tab: "market-data", label: "Keep minute candles after the day", detail: "Save candles to Parquet", keywords: "parquet candles storage", target: "md-keep-candles" },
  { tab: "market-data", label: "Keep raw ticks", detail: "Days of compressed tick files", keywords: "ticks storage retention days", target: "md-tick_days" },
  { tab: "market-data", label: "Fail over after a silent connection", detail: "Move instruments to their backup", keywords: "failover backup stale timeout seconds", target: "md-stale_seconds" },
  { tab: "market-data", label: "Move back to the primary", detail: "How long the primary must be healthy", keywords: "failover backup stable seconds", target: "md-stable_seconds" },
  { tab: "market-data", label: "Download historical data", detail: "1-minute candles after each trading day", keywords: "history download candles", target: "md-history" },
  { tab: "market-data", label: "Spot and equity history", detail: "Days of index, stock and ETF history", keywords: "history days equity futures", target: "md-history_equity_days" },
  { tab: "market-data", label: "Option history", detail: "Days of option history", keywords: "history days options strikes expiry", target: "md-history_option_days" },
  { tab: "market-data", label: "Download history from", detail: "Which broker accounts supply history", keywords: "history broker account order source" },
  { tab: "position-check", label: "Check positions at the broker", detail: "Alert when the broker differs from the legs", keywords: "position mismatch broker differs net reconcile watcher alert", target: "position-check-enabled" },
  { tab: "position-check", label: "Position check interval", detail: "How often broker positions are read", keywords: "position mismatch seconds every", target: "position-check-every_seconds" },
  { tab: "position-check", label: "Reads before a position alert", detail: "Differing reads in a row", keywords: "position mismatch reads confirm", target: "position-check-reads" },
  { tab: "position-check", label: "Warn when positions can't be read", detail: "Failed reads in a row before a warning", keywords: "position unreadable logged out ip whitelist error warning", target: "position-check-unreadable_reads" },
  { tab: "schedules", label: "Market calendar sync", detail: "Daily job time", keywords: "holidays schedule ist", target: "schedule-calendar.sync" },
  { tab: "schedules", label: "Stock lists", detail: "Daily job time", keywords: "universes nifty schedule ist", target: "schedule-streams.universes" },
  { tab: "schedules", label: "Instrument lists", detail: "Daily job time", keywords: "instrument master symbols schedule ist", target: "schedule-instruments.refresh" },
  { tab: "schedules", label: "Updates cleanup", detail: "Daily job time", keywords: "delete old updates schedule ist", target: "schedule-updates.cleanup" },
  { tab: "schedules", label: "Minute candles", detail: "Daily job time", keywords: "parquet persist schedule ist", target: "schedule-candles.persist" },
  { tab: "schedules", label: "NSE & BSE history", detail: "Daily job time", keywords: "historical download schedule ist", target: "schedule-history.nse_bse" },
  { tab: "schedules", label: "MCX history", detail: "Daily job time", keywords: "historical download commodity schedule ist", target: "schedule-history.mcx" },
  { tab: "market-hours", label: "Trading sessions", detail: "Default Mon–Fri sessions in IST", keywords: "market hours open close nse bse mcx session" },
  { tab: "market-hours", label: "Pre-open", detail: "Pre-open session times", keywords: "market hours pre open auction" },
  { tab: "usage", label: "Send anonymous usage statistics", detail: "Broker speed and usage counts sent to Volrix", keywords: "telemetry analytics privacy anonymous statistics tracking opt out data collection", target: "usage-enabled" },
  { tab: "usage", label: "Count this install", detail: "A random ID and the app version, once a day", keywords: "telemetry install count privacy opt out tracking", target: "install-count" },
  { tab: "usage", label: "See what's sent", detail: "The last usage report, exactly as sent", keywords: "telemetry report json privacy", target: "usage-report" },
  { tab: "usage", label: "Reset usage statistics ID", detail: "Make a new random ID", keywords: "telemetry instance id reset privacy", target: "usage-reset-id" },
];

function isTab(value: string | null): value is SettingsTab {
  return TABS.some((tab) => tab.id === value);
}

function labelOf(tab: SettingsTab): string {
  return TABS.find((item) => item.id === tab)?.label ?? "Settings";
}

function withTab(pathname: string, search: string, tab: SettingsTab | null): string {
  const params = new URLSearchParams(search);
  if (tab) params.set(PARAM, tab);
  else params.delete(PARAM);
  const query = params.toString();
  return query ? `${pathname}?${query}` : pathname;
}

function here(tab: SettingsTab | null): string {
  return withTab(window.location.pathname, window.location.search, tab);
}

export function openSettings(tab: SettingsTab = "general") {
  window.history.pushState(null, "", here(tab));
}

export function SettingsLink({
  tab = "general",
  className,
  children,
}: {
  tab?: SettingsTab;
  className?: string;
  children: ReactNode;
}) {
  return (
    <a
      href={`/settings?tab=${tab}`}
      className={className}
      onClick={(event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
        event.preventDefault();
        openSettings(tab);
      }}
    >
      {children}
    </a>
  );
}

function search(query: string): Entry[] {
  const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (terms.length === 0) return [];
  return ENTRIES.filter((entry) => {
    const text = `${entry.label} ${entry.detail} ${entry.keywords ?? ""} ${labelOf(entry.tab)}`.toLowerCase();
    return terms.every((term) => text.includes(term));
  });
}

export function SettingsDialog({ email }: { email: string }) {
  const value = useSearchParams().get(PARAM);
  if (value === null) return null;
  return <SettingsModal tab={isTab(value) ? value : "general"} email={email} />;
}

function SettingsModal({ tab, email }: { tab: SettingsTab; email: string }) {
  const pathname = usePathname();
  const params = useSearchParams();
  const dialog = useRef<HTMLDialogElement>(null);
  const searchBox = useRef<HTMLInputElement>(null);
  const pressed = useRef<EventTarget | null>(null);
  const [visited, setVisited] = useState<SettingsTab[]>([tab]);
  const [query, setQuery] = useState("");
  const [focus, setFocus] = useState<{ target: string } | null>(null);
  const [picked, setPicked] = useState(tab !== "general");

  const results = search(query);
  const searching = query.trim().length > 0;
  const shown = searching ? TABS.filter((item) => results.some((entry) => entry.tab === item.id)) : TABS;
  const mounted = visited.includes(tab) ? visited : [...visited, tab];
  const returnTo = withTab(pathname, params.toString(), "volrix-accounts");

  useEffect(() => {
    const node = dialog.current;
    if (!node) return;
    if (!node.open) node.showModal();
    if (window.matchMedia("(pointer: fine)").matches) searchBox.current?.focus();
    else node.focus();
  }, []);

  useEffect(() => {
    if (!focus) return;
    let tries = 0;
    let timer = 0;
    let clear = 0;
    const find = () => {
      const node = dialog.current?.querySelector<HTMLElement>(`[id="${focus.target}"]`);
      if (!node) {
        if (++tries < 40) timer = window.setTimeout(find, 75);
        return;
      }
      const row = node.closest<HTMLElement>(".field, .switch-row, .schedule-row, .settings-row") ?? node;
      row.scrollIntoView({ block: "center", behavior: "smooth" });
      node.focus({ preventScroll: true });
      row.classList.add("settings-flash");
      clear = window.setTimeout(() => row.classList.remove("settings-flash"), 1600);
    };
    find();
    return () => {
      window.clearTimeout(timer);
      window.clearTimeout(clear);
    };
  }, [focus]);

  function close() {
    window.history.replaceState(null, "", here(null));
  }

  function go(next: SettingsTab, target?: string) {
    setVisited((current) => [...new Set([...current, tab, next])]);
    setQuery("");
    setFocus(target ? { target } : null);
    setPicked(true);
    if (next !== tab) window.history.replaceState(null, "", here(next));
  }

  function onSearchKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter" && results[0]) {
      event.preventDefault();
      go(results[0].tab, results[0].target);
    }
  }

  function onBackdrop(event: MouseEvent<HTMLDialogElement>) {
    if (event.target === dialog.current && pressed.current === dialog.current) close();
  }

  return (
    <dialog
      ref={dialog}
      className="settings-dialog"
      aria-labelledby="settings-dialog-title"
      onCancel={(event) => {
        event.preventDefault();
        if (searching) setQuery("");
        else close();
      }}
      onClose={close}
      onMouseDown={(event) => {
        pressed.current = event.target;
      }}
      onClick={onBackdrop}
    >
      <div className="settings-frame" data-view={picked ? "detail" : "list"} data-searching={searching || undefined}>
        <aside className="settings-side">
          <div className="settings-side-head">
            <h2 id="settings-dialog-title" className="settings-side-title">
              Settings
            </h2>
            <button
              type="button"
              className="side-icon-button settings-close settings-list-close"
              aria-label="Close settings"
              onClick={close}
            >
              <CloseIcon size={18} />
            </button>
          </div>
          <label className="settings-search">
            <SearchIcon size={15} />
            <input
              ref={searchBox}
              type="search"
              placeholder="Search settings"
              aria-label="Search settings"
              aria-controls="settings-pane"
              autoComplete="off"
              spellCheck={false}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={onSearchKey}
            />
          </label>
          <nav className="settings-tabs" aria-label="Settings sections">
            {shown.map(({ id, label, icon: Glyph }) => {
              const count = searching ? results.filter((entry) => entry.tab === id).length : 0;
              return (
                <button
                  key={id}
                  type="button"
                  className="settings-tab"
                  aria-current={!searching && id === tab ? "page" : undefined}
                  onClick={() => go(id)}
                >
                  <Glyph size={16} />
                  <span>{label}</span>
                  {count > 0 && <span className="settings-tab-count">{count}</span>}
                </button>
              );
            })}
          </nav>
          {searching && (
            <div className="settings-side-results">
              <SearchResults query={query} results={results} onPick={go} />
            </div>
          )}
        </aside>
        <section id="settings-pane" className="settings-pane" aria-label={searching ? "Search results" : labelOf(tab)}>
          <header className="settings-pane-header">
            <button
              type="button"
              className="side-icon-button settings-back"
              aria-label="All settings"
              onClick={() => setPicked(false)}
            >
              <ChevronIcon size={18} />
            </button>
            <h3>{searching ? "Search results" : labelOf(tab)}</h3>
            <button type="button" className="side-icon-button settings-close" aria-label="Close settings" onClick={close}>
              <CloseIcon size={18} />
            </button>
          </header>
          <div className="settings-pane-body general-page workspace-settings">
            {searching && <SearchResults query={query} results={results} onPick={go} />}
            {mounted.map((id) => (
              <div key={id} className="settings-panel" hidden={searching || id !== tab}>
                <Panel tab={id} email={email} returnTo={returnTo} />
              </div>
            ))}
          </div>
        </section>
      </div>
    </dialog>
  );
}

function SearchResults({
  query,
  results,
  onPick,
}: {
  query: string;
  results: Entry[];
  onPick: (tab: SettingsTab, target?: string) => void;
}) {
  if (results.length === 0) {
    return (
      <div className="settings-empty">
        <p className="cell-title">No settings match &ldquo;{query.trim()}&rdquo;</p>
        <p className="muted">Try another word, like Telegram, Greeks or history.</p>
      </div>
    );
  }
  return (
    <ul className="settings-results" aria-live="polite">
      {results.map((entry) => (
        <li key={`${entry.tab}-${entry.label}`}>
          <button type="button" className="settings-result" onClick={() => onPick(entry.tab, entry.target)}>
            <span className="cell-title">{entry.label}</span>
            <span className="cell-meta">
              {labelOf(entry.tab)} · {entry.detail}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function Panel({ tab, email, returnTo }: { tab: SettingsTab; email: string; returnTo: string }) {
  switch (tab) {
    case "general":
      return <GeneralPanel />;
    case "account":
      return <AccountPanel email={email} />;
    case "security":
      return <SecurityPanel />;
    case "telegram":
      return <TelegramCard />;
    case "volrix-accounts":
      return <VolrixCard returnTo={returnTo} />;
    case "static-ips":
      return (
        <div className="connections settings-connections">
          <StaticIps />
        </div>
      );
    case "domain":
      return <DomainCard />;
    case "instruments":
      return (
        <div className="connections settings-connections connections-instruments">
          <InstrumentsPanel />
        </div>
      );
    case "market-data":
      return <MarketDataCard />;
    case "limits":
      return <LimitsCard />;
    case "position-check":
      return <PositionCheckCard />;
    case "schedules":
      return <SchedulesCard />;
    case "market-hours":
      return <MarketHoursCard />;
    case "usage":
      return <UsageCard />;
  }
}

function GeneralPanel() {
  const { choice, pick } = useTheme();
  return (
    <div className="settings-rows">
      <div className="settings-row">
        <div className="settings-row-text">
          <span className="settings-row-label" id="settings-theme-label">
            Theme
          </span>
          <span className="field-hint">System follows your device.</span>
        </div>
        <div
          id="settings-theme"
          className="settings-theme"
          role="radiogroup"
          aria-labelledby="settings-theme-label"
          tabIndex={-1}
        >
          {THEME_CHOICES.map(({ value, label, icon: Glyph }) => (
            <button
              key={value}
              type="button"
              role="radio"
              aria-checked={choice === value}
              className="settings-theme-option"
              onClick={() => pick(value)}
            >
              <Glyph size={15} />
              {label}
            </button>
          ))}
        </div>
      </div>
      <DeltaCurrencyRow />
    </div>
  );
}

function DeltaCurrencyRow() {
  const { settings: current, loaded } = useFundsSettings();
  const [saving, setSaving] = useState<FundsCurrency | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const rate = rateText(current.usd_inr);
  const choices: { value: FundsCurrency; label: string }[] = [
    { value: "INR", label: `INR · ${rate} per $` },
    { value: "USD", label: "USD" },
  ];

  async function choose(value: FundsCurrency) {
    if (value === current.delta_currency || saving) return;
    setFailure(null);
    setSaving(value);
    try {
      await saveFundsCurrency(value);
    } catch (error) {
      setFailure(toApiError(error, "Couldn't save the choice. Try again.").message);
    } finally {
      setSaving(null);
    }
  }

  return (
    <div className="settings-row">
      <div className="settings-row-text">
        <span className="settings-row-label" id="settings-delta-currency-label">
          Show Delta Exchange amounts in
        </span>
        <span className="field-hint">
          {failure ? (
            <span className="text-danger">{failure}</span>
          ) : (
            `Delta reports USD. Rupees use its fixed ${rate} per $. An account's max loss and target for the day follow this too.`
          )}
        </span>
      </div>
      <div
        id="settings-delta-currency"
        className="settings-theme"
        role="radiogroup"
        aria-labelledby="settings-delta-currency-label"
        aria-busy={saving !== null || !loaded || undefined}
        tabIndex={-1}
      >
        {choices.map(({ value, label }) => (
          <button
            key={value}
            type="button"
            role="radio"
            aria-checked={(saving ?? current.delta_currency) === value}
            className="settings-theme-option"
            disabled={!loaded}
            onClick={() => void choose(value)}
          >
            {label}
          </button>
        ))}
      </div>
    </div>
  );
}

function AccountPanel({ email }: { email: string }) {
  return (
    <div className="settings-rows">
      <div className="settings-row" id="settings-account" tabIndex={-1}>
        <div className="settings-row-text">
          <span className="settings-row-label">Signed in as</span>
          <span className="field-hint">Use the account menu to sign out.</span>
        </div>
        <span className="settings-row-value">{email}</span>
      </div>
      <PasswordForm email={email} />
    </div>
  );
}

const MIN_PASSWORD_LENGTH = 6;

function PasswordForm({ email }: { email: string }) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const [revokeTokens, setRevokeTokens] = useState(true);
  const [errors, setErrors] = useState<Errors>({});
  const [message, setMessage] = useState<Message | null>(null);
  const [saving, setSaving] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setMessage(null);
    const local: Errors = {};
    if (!current) local.current_password = "Enter your current password.";
    if (next.length < MIN_PASSWORD_LENGTH) local.new_password = `Use at least ${MIN_PASSWORD_LENGTH} characters.`;
    else if (repeat !== next) local.repeat = "The passwords don't match.";
    setErrors(local);
    if (Object.keys(local).length > 0) return;
    setSaving(true);
    try {
      await api<void>("/auth/password", {
        body: { current_password: current, new_password: next, revoke_tokens: revokeTokens },
      });
      setCurrent("");
      setNext("");
      setRepeat("");
      setMessage({
        tone: "success",
        text: revokeTokens
          ? "Password changed. Other browsers were signed out and API tokens were revoked."
          : "Password changed. Other browsers were signed out. API tokens still work.",
      });
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      if (apiError && Object.keys(apiError.fields).length > 0) setErrors(apiError.fields);
      else setMessage({ tone: "danger", text: toApiError(error, "Couldn't change the password. Try again.").message });
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="form settings-password" onSubmit={submit} noValidate>
      <div className="settings-row-text">
        <span className="settings-row-label">Change password</span>
        <span className="field-hint">Other browsers are signed out.</span>
      </div>
      <input type="text" name="username" autoComplete="username" value={email} readOnly hidden />
      <TextField
        id="account-current-password"
        label="Current password"
        type="password"
        autoComplete="current-password"
        value={current}
        onChange={(event) => setCurrent(event.target.value)}
        error={errors.current_password}
      />
      <TextField
        id="account-new-password"
        label="New password"
        type="password"
        autoComplete="new-password"
        hint={`At least ${MIN_PASSWORD_LENGTH} characters.`}
        value={next}
        onChange={(event) => setNext(event.target.value)}
        error={errors.new_password}
      />
      <TextField
        id="account-repeat-password"
        label="Repeat the new password"
        type="password"
        autoComplete="new-password"
        value={repeat}
        onChange={(event) => setRepeat(event.target.value)}
        error={errors.repeat}
      />
      <label className="settings-check">
        <input type="checkbox" checked={revokeTokens} onChange={(event) => setRevokeTokens(event.target.checked)} />
        <span>
          Revoke every API token
          <small>Scripts and assistants need a new token afterwards. Untick to keep the tokens working.</small>
        </span>
      </label>
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
      <div className="form-actions form-actions-start">
        <Button variant="primary" type="submit" busy={saving} busyLabel="Changing…">
          Change password
        </Button>
      </div>
    </form>
  );
}

function TelegramCard() {
  const telegram = useApi<TelegramSettings>("/settings/telegram");
  return (
    <Card
      title="Telegram"
      description="Send updates to a Telegram chat through your own bot."
      actions={
        telegram.data && (
          <StatusPill tone={telegram.data.enabled ? "success" : "neutral"}>
            {telegram.data.enabled ? "Enabled" : "Paused"}
          </StatusPill>
        )
      }
    >
      {telegram.error && <Notice tone="danger">{telegram.error.message}</Notice>}
      {telegram.data ? (
        <TelegramForm initial={telegram.data} onSaved={telegram.setData} />
      ) : (
        !telegram.error && <Skeleton lines={5} />
      )}
    </Card>
  );
}

type Errors = Record<string, string | undefined>;
type Message = { tone: "success" | "danger"; text: string };

const CONTROL_MODES: { value: TelegramControl; label: string }[] = [
  { value: "off", label: "Off" },
  { value: "read", label: "Read only" },
  { value: "act", label: "Read and act" },
];

const CONTROL_ACT_WARNING =
  "The bot can then start and stop strategies, pause entries, log accounts in and use the kill switch, which exits real positions at market. Each action asks for a tap on Confirm in Telegram first.";

function controlStatus(settings: TelegramSettings): { tone: Tone; text: string } | null {
  if (settings.control === "off") return null;
  switch (settings.control_state) {
    case "listening":
      return { tone: "success", text: "Listening for commands" };
    case "error":
      return { tone: "danger", text: settings.control_error ?? "Can't read the bot's messages" };
    default:
      return { tone: "info", text: "Starting…" };
  }
}

function TelegramControlFields({
  initial,
  control,
  onControl,
  users,
  onUsers,
  errors,
}: {
  initial: TelegramSettings;
  control: TelegramControl;
  onControl: (value: TelegramControl) => void;
  users: string;
  onUsers: (value: string) => void;
  errors: Errors;
}) {
  const status = control === initial.control ? controlStatus(initial) : null;
  return (
    <fieldset className="field telegram-control">
      <div className="settings-row">
        <div className="settings-row-text">
          <span className="settings-row-label" id="telegram-control-label">
            Control from Telegram
          </span>
          <span className="field-hint">
            {status ? (
              <StatusPill tone={status.tone}>{status.text}</StatusPill>
            ) : (
              "The bot answers /status, /strategies, /problems and /accounts in this chat."
            )}
          </span>
        </div>
        <div id="telegram-control" className="settings-theme" role="radiogroup" aria-labelledby="telegram-control-label" tabIndex={-1}>
          {CONTROL_MODES.map(({ value, label }) => (
            <button
              key={value}
              type="button"
              role="radio"
              aria-checked={control === value}
              className="settings-theme-option"
              onClick={() => onControl(value)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      {errors.control && <p className="field-error">{errors.control}</p>}
      {control === "act" && <p className="field-hint telegram-control-warning">{CONTROL_ACT_WARNING}</p>}
      {control !== "off" && (
        <TextField
          id="telegram-control-users"
          label="Who can give commands"
          autoComplete="off"
          spellCheck={false}
          inputMode="numeric"
          placeholder="e.g. 123456789, 987654321"
          hint="In a private chat with the bot, you can already. In a group, add each person's Telegram user ID: the bot tells people their ID when they try a command."
          value={users}
          onChange={(event) => onUsers(event.target.value)}
          error={errors.control_users}
        />
      )}
    </fieldset>
  );
}

function TelegramForm({
  initial,
  onSaved,
}: {
  initial: TelegramSettings;
  onSaved: (settings: TelegramSettings) => void;
}) {
  const [token, setToken] = useState("");
  const [chatId, setChatId] = useState(initial.chat_id);
  const [levels, setLevels] = useState<UpdateLevel[]>(initial.levels);
  const [enabled, setEnabled] = useState(initial.enabled);
  const [control, setControl] = useState<TelegramControl>(initial.control);
  const [users, setUsers] = useState(initial.control_users.join(", "));
  const [errors, setErrors] = useState<Errors>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<Message | null>(null);
  const [chats, setChats] = useState<TelegramChat[] | null>(null);
  const [finding, setFinding] = useState(false);
  const [testing, setTesting] = useState(false);

  const typedToken = token.trim() || undefined;

  function fail(error: unknown, fallback: string) {
    const apiError = error instanceof ApiError ? error : null;
    if (apiError && Object.keys(apiError.fields).length > 0) {
      setErrors(apiError.fields);
      return null;
    }
    return toApiError(error, fallback).message;
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrors({});
    setFailure(null);
    setMessage(null);
    setSaving(true);
    try {
      const saved = await api<TelegramSettings>("/settings/telegram", {
        method: "PUT",
        body: {
          bot_token: typedToken,
          chat_id: chatId.trim(),
          levels,
          enabled,
          control,
          control_users: users.split(/[\s,]+/).filter(Boolean),
        },
      });
      onSaved(saved);
      setToken("");
      setChatId(saved.chat_id);
      setLevels(saved.levels);
      setEnabled(saved.enabled);
      setControl(saved.control);
      setUsers(saved.control_users.join(", "));
      setMessage({ tone: "success", text: "Saved." });
    } catch (error) {
      setFailure(fail(error, "Couldn't save the Telegram settings. Try again."));
    } finally {
      setSaving(false);
    }
  }

  async function findChats() {
    setErrors((current) => ({ ...current, bot_token: undefined }));
    setMessage(null);
    setChats(null);
    setFinding(true);
    try {
      const found = await api<{ chats: TelegramChat[] }>("/settings/telegram/chats", {
        body: typedToken ? { bot_token: typedToken } : {},
      });
      setChats(found.chats);
    } catch (error) {
      const text = fail(error, "Couldn't reach Telegram. Try again.");
      if (text) setMessage({ tone: "danger", text });
    } finally {
      setFinding(false);
    }
  }

  async function sendTest() {
    setMessage(null);
    setTesting(true);
    try {
      const result = await api<{ ok: boolean; chat_id: string }>("/settings/telegram/test", {
        body: { bot_token: typedToken, chat_id: chatId.trim() || undefined },
      });
      setMessage({ tone: "success", text: `Test message sent to chat ${result.chat_id}. Check Telegram.` });
    } catch (error) {
      const text = fail(error, "Couldn't send the test message. Try again.");
      if (text) setMessage({ tone: "danger", text });
    } finally {
      setTesting(false);
    }
  }

  return (
    <form className="form telegram-form" onSubmit={onSubmit} noValidate>
      {failure && <FormAlert>{failure}</FormAlert>}
      {initial.bot_token_error && <FormAlert>{initial.bot_token_error}</FormAlert>}

      <div className="telegram-fields">
        <TextField
          id="telegram-bot-token"
          label="Bot token"
          type="password"
          autoComplete="new-password"
          spellCheck={false}
          placeholder={initial.bot_token_set ? "Saved · enter a new value to replace it" : "123456789:AA…"}
          hint="From @BotFather in Telegram."
          value={token}
          onChange={(event) => setToken(event.target.value)}
          error={errors.bot_token}
        />

        <div className="field">
          <label htmlFor="telegram-chat-id">Chat ID</label>
          <div className="input-with-action">
            <input
              id="telegram-chat-id"
              name="telegram-chat-id"
              autoComplete="off"
              spellCheck={false}
              inputMode="numeric"
              placeholder="e.g. 123456789"
              value={chatId}
              onChange={(event) => setChatId(event.target.value)}
              aria-invalid={errors.chat_id ? true : undefined}
              aria-describedby={errors.chat_id ? "telegram-chat-id-error" : "telegram-chat-id-hint"}
            />
            <Button onClick={findChats} busy={finding} busyLabel="Looking…">
              Find my chat ID
            </Button>
          </div>
          {errors.chat_id ? (
            <p id="telegram-chat-id-error" className="field-error">
              {errors.chat_id}
            </p>
          ) : (
            <p id="telegram-chat-id-hint" className="field-hint">
              Send /start to your bot, then Find my chat ID.
            </p>
          )}
        </div>
      </div>

      {chats && chats.length === 0 && (
        <Notice tone="warning">
          No chats yet. Send /start to your bot and try again.
        </Notice>
      )}
      {chats && chats.length > 0 && (
        <div className="field">
          <span className="field-label">Chats that messaged your bot</span>
          <ul className="picker-results telegram-chats">
            {chats.map((chat) => (
              <li key={chat.id}>
                <button
                  type="button"
                  className="picker-option"
                  aria-pressed={chat.id === chatId}
                  onClick={() => {
                    setChatId(chat.id);
                    setErrors((current) => ({ ...current, chat_id: undefined }));
                  }}
                >
                  <span>
                    <span className="cell-title">{chat.name || "Unnamed chat"}</span>
                    <span className="cell-meta">{chat.type}</span>
                  </span>
                  <span className="picker-option-side mono">{chat.id}</span>
                </button>
              </li>
            ))}
          </ul>
          <p className="field-hint">Pick one to use it as the chat ID.</p>
        </div>
      )}

      <fieldset className="field telegram-levels">
        <legend className="field-label">Alert levels</legend>
        <div
          id="telegram-levels"
          className="toggle-row"
          role="group"
          aria-label="Alert levels"
          aria-describedby={errors.levels ? "telegram-levels-error" : "telegram-levels-hint"}
          tabIndex={-1}
        >
          {LEVELS.map((level) => {
            const on = levels.includes(level.value);
            return (
              <button
                key={level.value}
                type="button"
                role="checkbox"
                className="toggle-chip"
                aria-checked={on}
                onClick={() => {
                  setLevels(
                    LEVELS.map((item) => item.value).filter((value) =>
                      value === level.value ? !on : levels.includes(value),
                    ),
                  );
                  setErrors((current) => ({ ...current, levels: undefined }));
                }}
              >
                {level.label}
              </button>
            );
          })}
        </div>
        {errors.levels ? (
          <p id="telegram-levels-error" className="field-error">
            {errors.levels}
          </p>
        ) : (
          <p id="telegram-levels-hint" className="field-hint">
            {levels.length === 0 ? "Choose at least one level." : "Only these levels are sent."}
          </p>
        )}
      </fieldset>

      <Switch
        id="telegram-enabled"
        checked={enabled}
        onChange={setEnabled}
        label="Send updates to Telegram"
        description={errors.enabled ?? "Off pauses delivery and keeps the settings."}
      />

      <TelegramControlFields
        initial={initial}
        control={control}
        onControl={(value) => {
          setControl(value);
          setErrors((current) => ({ ...current, control: undefined, control_users: undefined }));
        }}
        users={users}
        onUsers={(value) => {
          setUsers(value);
          setErrors((current) => ({ ...current, control_users: undefined }));
        }}
        errors={errors}
      />

      {message && <Notice tone={message.tone}>{message.text}</Notice>}

      <div className="form-actions form-actions-start">
        <Button variant="primary" type="submit" busy={saving} busyLabel="Saving…">
          Save
        </Button>
        <Button onClick={sendTest} busy={testing} busyLabel="Sending…">
          Send test message
        </Button>
      </div>
    </form>
  );
}
