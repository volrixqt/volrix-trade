"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";

import { ApiError, api, toApiError, type Account, type HistoryStatus, type MarketDataSettings } from "@/lib/api";
import { useApi } from "@/lib/use-api";

import { BrokerMark } from "./broker-mark";
import { FormAlert } from "./form-alert";
import { Button, Card, Notice, Skeleton, Switch } from "./ui";

export function MarketDataCard() {
  const settings = useApi<MarketDataSettings>("/settings/market-data");
  return (
    <Card
      title="Market data"
      description="What the stream keeps and which history is downloaded. Changes apply within seconds."
    >
      {settings.error && <Notice tone="danger">{settings.error.message}</Notice>}
      {settings.data ? (
        <MarketDataForm initial={settings.data} onSaved={settings.setData} />
      ) : (
        !settings.error && <Skeleton lines={5} />
      )}
    </Card>
  );
}

type Numbers = Pick<
  MarketDataSettings,
  "tick_days" | "stale_seconds" | "stable_seconds" | "history_equity_days" | "history_option_days"
>;

type NumberField = { key: keyof Numbers; label: string; hint: string; min: number; max: number };

const NUMBERS: NumberField[] = [
  {
    key: "tick_days",
    label: "Keep raw ticks for (days)",
    hint: "0 deletes them after the day; up to 90.",
    min: 0,
    max: 90,
  },
  {
    key: "stale_seconds",
    label: "Fail over after a silent connection for (seconds)",
    hint: "A silent connection moves its instruments to their backup. 0 turns it off.",
    min: 0,
    max: 3600,
  },
  {
    key: "stable_seconds",
    label: "Move back after the primary is healthy for (seconds)",
    hint: "How long the primary must tick again before instruments move back.",
    min: 5,
    max: 3600,
  },
];

const HISTORY_NUMBERS: NumberField[] = [
  {
    key: "history_equity_days",
    label: "Spot and equity history (days)",
    hint: "Indices, stocks, ETFs and futures. 30 to 1825.",
    min: 30,
    max: 1825,
  },
  {
    key: "history_option_days",
    label: "Option history (days)",
    hint: "Every strike of each selected expiry. 7 to 365.",
    min: 7,
    max: 365,
  },
];

const ALL_NUMBERS = [...NUMBERS, ...HISTORY_NUMBERS];

const BROKER_ORDER = ["kite", "fyers", "angelone", "fivepaisa", "arrow", "upstox", "nubra", "pocketful", "kotak"];

function automaticOrder<T extends { id: number; broker: string }>(accounts: T[]): T[] {
  const rank = (broker: string) => {
    const index = BROKER_ORDER.indexOf(broker);
    return index === -1 ? BROKER_ORDER.length : index;
  };
  return [...accounts].sort((a, b) => rank(a.broker) - rank(b.broker) || a.id - b.id);
}

function aboutDays(text: string): string | undefined {
  if (!/^\d+$/.test(text.trim())) return undefined;
  const days = Number(text);
  if (days <= 0) return undefined;
  const round = (value: number) => Math.round(value * 10) / 10;
  if (days >= 365) {
    const years = round(days / 365);
    return `${days} days ≈ ${years} year${years === 1 ? "" : "s"}`;
  }
  if (days >= 28) {
    const months = Math.round(days / 30.4);
    return `${days} days ≈ ${months} month${months === 1 ? "" : "s"}`;
  }
  const weeks = round(days / 7);
  return `${days} days ≈ ${weeks} week${weeks === 1 ? "" : "s"}`;
}

function NumberInput({
  item,
  value,
  error,
  hint,
  onChange,
}: {
  item: NumberField;
  value: string;
  error: string | undefined;
  hint?: string;
  onChange: (value: string) => void;
}) {
  return (
    <div className="field field-narrow-number">
      <label htmlFor={`md-${item.key}`}>{item.label}</label>
      <input
        id={`md-${item.key}`}
        inputMode="numeric"
        value={value}
        aria-invalid={error ? true : undefined}
        onChange={(event) => onChange(event.target.value)}
      />
      <p className="field-hint">
        {hint && <>{hint}. </>}
        {item.hint}
      </p>
      {error && <p className="field-error">{error}</p>}
    </div>
  );
}

function MarketDataForm({
  initial,
  onSaved,
}: {
  initial: MarketDataSettings;
  onSaved: (value: MarketDataSettings) => void;
}) {
  const [value, setValue] = useState<MarketDataSettings>(initial);
  const [numbers, setNumbers] = useState<Record<string, string>>(
    Object.fromEntries(ALL_NUMBERS.map((item) => [item.key, String(initial[item.key])])),
  );
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [failure, setFailure] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFailure(null);
    setSaved(false);
    const local: Record<string, string> = {};
    const parsed: Record<string, number> = {};
    for (const item of ALL_NUMBERS) {
      const text = numbers[item.key].trim();
      const number = Number(text);
      if (!/^\d+$/.test(text) || number < item.min || number > item.max) {
        local[item.key] = `Use a whole number from ${item.min} to ${item.max}.`;
      } else {
        parsed[item.key] = number;
      }
    }
    setErrors(local);
    if (Object.keys(local).length > 0) return;
    setSaving(true);
    try {
      const result = await api<MarketDataSettings>("/settings/market-data", {
        method: "PUT",
        body: { ...value, ...parsed },
      });
      setValue(result);
      onSaved(result);
      setSaved(true);
    } catch (error) {
      const apiError = error instanceof ApiError ? error : null;
      if (apiError && Object.keys(apiError.fields).length > 0) setErrors(apiError.fields);
      else setFailure(toApiError(error, "Couldn't save the settings. Try again.").message);
    } finally {
      setSaving(false);
    }
  }

  const setNumber = (key: string) => (text: string) => setNumbers((current) => ({ ...current, [key]: text }));

  return (
    <form className="form" onSubmit={submit} noValidate>
      {failure && <FormAlert>{failure}</FormAlert>}
      <Switch
        id="md-open-interest"
        checked={value.open_interest}
        onChange={(checked) => setValue((current) => ({ ...current, open_interest: checked }))}
        label="Stream open interest"
        description="Off saves a subscription slot per contract on 5paisa."
      />
      <Switch
        id="md-greeks"
        checked={value.greeks}
        onChange={(checked) => setValue((current) => ({ ...current, greeks: checked }))}
        label="Calculate Greeks"
        description="IV, delta, gamma, theta and vega per option candle."
      />
      <Switch
        id="md-keep-candles"
        checked={value.keep_candles}
        onChange={(checked) => setValue((current) => ({ ...current, keep_candles: checked }))}
        label="Keep minute candles after the day"
        description="Saves candles and Greeks to Parquet after midnight."
      />
      {NUMBERS.map((item) => (
        <NumberInput
          key={item.key}
          item={item}
          value={numbers[item.key]}
          error={errors[item.key]}
          onChange={setNumber(item.key)}
        />
      ))}
      <fieldset className="form-section md-history">
        <legend>Historical data</legend>
        <p className="section-help">
          1-minute candles of what you stream, after each trading day. See{" "}
          <Link href="/connections/history">Historical data</Link>.
        </p>
        <Switch
          id="md-history"
          checked={value.history}
          onChange={(checked) => setValue((current) => ({ ...current, history: checked }))}
          label="Download historical data"
          description="Off keeps the stored history as it is."
        />
        {errors.history && <p className="field-error">{errors.history}</p>}
        {HISTORY_NUMBERS.map((item) => (
          <NumberInput
            key={item.key}
            item={item}
            value={numbers[item.key]}
            error={errors[item.key]}
            hint={aboutDays(numbers[item.key])}
            onChange={setNumber(item.key)}
          />
        ))}
        <HistorySources
          value={value.history_accounts}
          onChange={(accounts) => setValue((current) => ({ ...current, history_accounts: accounts }))}
          error={errors.history_accounts}
        />
        <Switch
          id="md-history-split"
          checked={value.history_split}
          onChange={(checked) => setValue((current) => ({ ...current, history_split: checked }))}
          label="Split the download across these accounts"
          description="Each instrument still comes from one account. Off: the first account does everything and the others only step in when it fails."
        />
        {errors.history_split && <p className="field-error">{errors.history_split}</p>}
      </fieldset>
      {saved && <Notice tone="success">Saved.</Notice>}
      <div className="form-actions form-actions-start">
        <Button variant="primary" type="submit" busy={saving} busyLabel="Saving…">
          Save market data settings
        </Button>
      </div>
    </form>
  );
}

function HistorySources({
  value,
  onChange,
  error,
}: {
  value: number[];
  onChange: (value: number[]) => void;
  error: string | undefined;
}) {
  const accounts = useApi<Account[]>("/accounts");
  const status = useApi<HistoryStatus>("/history/status");
  const [custom, setCustom] = useState(value.length > 0);
  const supported = status.data?.brokers;
  const list = (accounts.data ?? []).filter((account) =>
    supported ? supported.includes(account.broker) : account.broker !== "paper",
  );
  const byId = new Map(list.map((account) => [account.id, account]));
  const sources = status.data?.sources ?? [];
  const sourceById = new Map(sources.map((source) => [source.account_id, source]));
  const brokerInfo = new Map(sources.map((source) => [source.broker, source]));
  const auto = automaticOrder(list);
  const chosen = value.filter((id) => byId.has(id));
  const others = auto.filter((account) => !chosen.includes(account.id));

  function move(index: number, offset: number) {
    const next = [...chosen];
    const [item] = next.splice(index, 1);
    next.splice(index + offset, 0, item);
    onChange(next);
  }

  function loggedIn(account: Account): boolean {
    return sourceById.get(account.id)?.logged_in ?? account.session.status === "active";
  }

  function tags(account: Account) {
    const info = brokerInfo.get(account.broker);
    if (!info) return null;
    return (
      <span className="tag-list">
        {!info.oi && (
          <span className="tag tag-danger" title="This broker's history doesn't carry open interest.">
            No OI
          </span>
        )}
        {!info.verified && (
          <span
            className="tag tag-warning"
            title="This broker's history download hasn't been checked on a real download yet."
          >
            Unverified
          </span>
        )}
      </span>
    );
  }

  function name(account: Account) {
    const on = loggedIn(account);
    return (
      <span className="account-order-name">
        {account.label}
        <span className={on ? "cell-meta" : "cell-meta text-warning"}>
          {account.broker_name} · {on ? "Logged in" : "Not logged in"}
        </span>
      </span>
    );
  }

  return (
    <fieldset className="field field-wide-list">
      <legend className="field-label">Download history from</legend>
      <div className="toggle-row" role="radiogroup" aria-label="Download history from">
        <button
          type="button"
          role="radio"
          className="toggle-chip"
          aria-checked={!custom}
          onClick={() => {
            setCustom(false);
            onChange([]);
          }}
        >
          Automatic
        </button>
        <button
          type="button"
          role="radio"
          className="toggle-chip"
          aria-checked={custom}
          onClick={() => {
            setCustom(true);
            if (chosen.length === 0) onChange(auto.map((account) => account.id));
          }}
        >
          Choose the order
        </button>
      </div>
      {accounts.error && <Notice tone="danger">{accounts.error.message}</Notice>}
      {accounts.loading && !accounts.data && <Skeleton lines={2} />}
      {accounts.data && list.length === 0 && (
        <p className="muted">
          Add a broker account on the <Link href="/connections/brokers">Brokers</Link> page first.
        </p>
      )}
      {accounts.data && list.length > 0 && !custom && (
        <ol className="account-order">
          {auto.map((account, index) => (
            <li key={account.id}>
              <span className="order-index" aria-hidden="true">
                {index + 1}
              </span>
              <BrokerMark broker={account.broker} size="sm" />
              {name(account)}
              {tags(account)}
            </li>
          ))}
        </ol>
      )}
      {accounts.data && list.length > 0 && custom && (
        <>
          {chosen.length > 0 ? (
            <ol className="account-order">
              {chosen.map((id, index) => {
                const account = byId.get(id);
                if (!account) return null;
                return (
                  <li key={id}>
                    <span className="order-index" aria-hidden="true">
                      {index + 1}
                    </span>
                    <BrokerMark broker={account.broker} size="sm" />
                    {name(account)}
                    {tags(account)}
                    <span className="account-order-actions">
                      <button
                        type="button"
                        className="icon-button"
                        onClick={() => move(index, -1)}
                        disabled={index === 0}
                        aria-label={`Move ${account.label} up`}
                      >
                        ↑
                      </button>
                      <button
                        type="button"
                        className="icon-button"
                        onClick={() => move(index, 1)}
                        disabled={index === chosen.length - 1}
                        aria-label={`Move ${account.label} down`}
                      >
                        ↓
                      </button>
                      <button
                        type="button"
                        className="icon-button"
                        onClick={() => onChange(chosen.filter((other) => other !== id))}
                        aria-label={`Leave out ${account.label}`}
                      >
                        ×
                      </button>
                    </span>
                  </li>
                );
              })}
            </ol>
          ) : (
            <p className="field-hint text-warning">No account is included, so the automatic order is used.</p>
          )}
          {others.length > 0 && (
            <div className="account-add" role="group" aria-label="Include an account">
              {others.map((account) => (
                <button
                  key={account.id}
                  type="button"
                  className="account-add-option"
                  onClick={() => onChange([...chosen, account.id])}
                >
                  <BrokerMark broker={account.broker} size="sm" />
                  <span>+ {account.label}</span>
                </button>
              ))}
            </div>
          )}
        </>
      )}
      <p className="field-hint">
        Every instrument is downloaded from the first logged-in account in this list that lists it; the accounts after
        it are fallbacks, unless you split the download below.{" "}
        {custom
          ? "Accounts left out are never used for history."
          : "Automatic: Kite, FYERS, Angel One, 5paisa, then by account number."}
      </p>
      {status.error && <p className="field-hint">Couldn&apos;t read the history status: {status.error.message}</p>}
      {error && <p className="field-error">{error}</p>}
    </fieldset>
  );
}
