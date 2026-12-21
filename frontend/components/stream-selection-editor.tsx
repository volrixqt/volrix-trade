"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  api,
  type ExpiryRule,
  type StreamCatalog,
  type StreamKind,
  type SelectionPreview,
  type StreamPreview,
  type StreamSelection,
  type StreamSelectionInput,
  type StreamUniverse,
} from "@/lib/api";
import { formatCount } from "@/lib/format";

import { BrokerMark } from "./broker-mark";
import { FormAlert } from "./form-alert";
import {
  CountChips,
  DAILY_MAX,
  DELTA_WEEKLY_MAX,
  GROUPS,
  KIND_GROUP,
  MARKETS,
  MONTHLY_MAX,
  NEAR_MAX,
  STRIKES,
  StockPicker,
  optionRule,
  streamAccounts,
  type Group,
  type Market,
  type Pick,
} from "./onboarding-market-data";
import { MessageList } from "./stream-editor";
import { Button, Skeleton } from "./ui";

type Expiries = { near: number; weekly: number; monthly: number };

const WEEKLY = new Set(MARKETS.filter((market) => market.weekly).map((market) => market.name));
const LABELS = new Map(MARKETS.map((market) => [market.name, market.label]));

const UNDERLYING_LABEL: Partial<Record<StreamKind, string>> = {
  index_options: "Include the index",
  index_futures: "Include the index",
  stock_fo: "Include the stock",
  commodities: "Include each option expiry's future",
  delta_crypto: "Include Delta's index",
};

function expiriesOf(selection: StreamSelection, weekly: boolean): { value: Expiries; exact: boolean } {
  const rule = selection.option_expiry;
  const none = { near: 0, weekly: 0, monthly: 0 };
  if (!selection.include_options && selection.kind !== "index_options") return { value: none, exact: true };
  const crypto = selection.kind === "delta_crypto";
  if (rule.rule === "nearest_and_monthly")
    return {
      value: { near: rule.count, weekly: rule.weekly ?? 0, monthly: rule.monthly ?? 0 },
      exact: crypto || (rule.weekly ?? 0) === 0,
    };
  if (rule.rule === "monthly") return { value: { ...none, monthly: rule.count }, exact: true };
  if (rule.rule === "nearest")
    return crypto || weekly
      ? { value: { ...none, near: rule.count }, exact: true }
      : { value: { ...none, monthly: rule.count }, exact: true };
  if (rule.rule === "nearest_plus_monthly") return { value: { ...none, near: rule.count, monthly: 1 }, exact: false };
  return { value: { ...none, monthly: 2 }, exact: false };
}

function plainRule(rule: ExpiryRule & { label?: string }): ExpiryRule {
  return { rule: rule.rule, count: rule.count, monthly: rule.monthly ?? 0, weekly: rule.weekly ?? 0 };
}

function inputOf(selection: StreamSelection): StreamSelectionInput {
  return {
    name: selection.name,
    kind: selection.kind,
    enabled: selection.enabled,
    underlyings: selection.underlyings,
    all_underlyings: selection.all_underlyings,
    universes: selection.universes,
    include_options: selection.include_options,
    option_expiry: plainRule(selection.option_expiry),
    include_futures: selection.include_futures,
    future_expiry: plainRule(selection.future_expiry),
    strikes: selection.strikes,
    all_strikes: selection.all_strikes ?? false,
    include_underlying: selection.include_underlying,
    accounts: selection.accounts,
    backup_account_id: selection.backup_account_id,
    hot_backup: selection.hot_backup,
  };
}

export function autoName(input: StreamSelectionInput): string {
  if (input.kind === "cash_equity") return "";
  if (input.kind === "delta_crypto") {
    const parts = [
      ...(input.include_futures ? ["perpetual"] : []),
      ...(input.include_options ? ["options"] : []),
    ];
    return `Crypto: ${input.underlyings.join(", ")} ${parts.join(" & ")}`.slice(0, 80);
  }
  let names = input.all_underlyings ? "All F&O stocks" : input.underlyings.slice(0, 3).join(", ");
  if (input.underlyings.length > 3) names += ` +${input.underlyings.length - 3}`;
  const options = input.include_options || input.kind === "index_options";
  const futures = input.include_futures || input.kind === "index_futures";
  const parts = [...(options ? ["options"] : []), ...(futures ? ["futures"] : [])];
  return `${names} ${parts.join(" & ")}`.slice(0, 80);
}

function same(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

function accountList(ids: number[], label: (id: number) => string): string {
  return ids.map(label).join(", ");
}

export function SelectionEditor({
  selection,
  catalog,
  universes,
  add,
  before,
  others,
  onClose,
  onSaved,
}: {
  selection: StreamSelection;
  others: StreamSelection[];
  catalog: StreamCatalog;
  universes: StreamUniverse[];
  add?: string[];
  before?: SelectionPreview;
  onClose: () => void;
  onSaved: () => void;
}) {
  const kind = selection.kind;
  const group: Group | undefined = KIND_GROUP[kind];
  const crypto = kind === "delta_crypto";
  const original = useMemo(() => inputOf(selection), [selection]);
  const wasAuto = selection.name === autoName(original);
  const [name, setName] = useState(wasAuto ? "" : selection.name);
  const [underlyings, setUnderlyings] = useState<string[]>(() => [
    ...selection.underlyings,
    ...(add ?? []).filter((item) => !selection.underlyings.includes(item)),
  ]);
  const [allUnderlyings, setAllUnderlyings] = useState(selection.all_underlyings);
  const [lists, setLists] = useState<string[]>(selection.universes);
  const weekly = kind === "index_options" && underlyings.some((item) => WEEKLY.has(item));
  const initial = useMemo(() => expiriesOf(selection, selection.underlyings.some((item) => WEEKLY.has(item))), [
    selection,
  ]);
  const [expiries, setExpiries] = useState<Expiries>(initial.value);
  const [expiriesTouched, setExpiriesTouched] = useState(false);
  const [futures, setFutures] = useState(selection.include_futures || kind === "index_futures");
  const [strikes, setStrikes] = useState(selection.all_strikes ? 0 : selection.strikes);
  const [withUnderlying, setWithUnderlying] = useState(selection.include_underlying);
  const eligible = streamAccounts(catalog, crypto);
  const [accounts, setAccounts] = useState<number[]>(selection.accounts);
  const [backup, setBackup] = useState<number | null>(selection.backup_account_id);
  const [hot, setHot] = useState(selection.backup_account_id === null ? true : selection.hot_backup);
  const [preview, setPreview] = useState<StreamPreview | null>(null);
  const [previewFor, setPreviewFor] = useState("");
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [counting, setCounting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [fields, setFields] = useState<Record<string, string>>({});
  const ticket = useRef(0);

  const byId = useMemo(() => new Map(catalog.accounts.map((account) => [account.id, account])), [catalog]);
  const labelOf = (id: number) => byId.get(id)?.label ?? `Account #${id}`;
  const ruleMarket: Market = { name: "", label: "", exchange: "", group: group ?? "index", weekly };
  const pick: Pick = { on: true, ...expiries, future: futures, strikes };
  const options =
    kind === "index_futures" || kind === "cash_equity"
      ? false
      : crypto
        ? expiries.near + expiries.weekly + expiries.monthly > 0
        : (weekly ? expiries.near : 0) + expiries.monthly > 0;

  const draft: StreamSelectionInput = {
    name: name.trim(),
    kind,
    enabled: selection.enabled,
    underlyings: kind === "cash_equity" ? [] : allUnderlyings ? [] : underlyings,
    all_underlyings: allUnderlyings,
    universes: kind === "cash_equity" ? lists : [],
    include_options: options,
    option_expiry: expiriesTouched ? optionRule(ruleMarket, pick) : original.option_expiry,
    include_futures: futures,
    future_expiry: original.future_expiry,
    strikes: strikes || original.strikes,
    all_strikes: options && strikes === 0,
    include_underlying: withUnderlying,
    accounts,
    backup_account_id: backup,
    hot_backup: backup !== null && hot,
  };
  const previewDraft = { ...draft, enabled: true };
  const draftKey = JSON.stringify(previewDraft);

  const patch: Partial<StreamSelectionInput> = {};
  for (const key of Object.keys(draft) as (keyof StreamSelectionInput)[]) {
    if (key === "enabled" || key === "name") continue;
    if (!same(draft[key], original[key])) (patch as Record<string, unknown>)[key] = draft[key];
  }
  if (!options && original.include_options === options) delete patch.all_strikes;
  if (!options && original.include_options === options) delete patch.strikes;
  const coverageChanged = Object.keys(patch).some((key) => !["accounts", "backup_account_id", "hot_backup"].includes(key));
  if (draft.name !== (wasAuto ? "" : selection.name)) patch.name = draft.name;
  else if (wasAuto && coverageChanged) patch.name = "";
  const dirty = Object.keys(patch).length > 0;

  const invalid =
    accounts.length === 0
      ? "Pick at least one account to stream from."
      : kind !== "cash_equity" && !allUnderlyings && underlyings.length === 0
        ? "Pick at least one market."
        : kind === "cash_equity" && lists.length === 0
          ? "Pick at least one stock list."
          : kind === "index_options" && !options
            ? "Pick at least one expiry. For futures only, add Index futures with + Add markets."
            : kind !== "index_options" && kind !== "index_futures" && kind !== "cash_equity" && !options && !futures
              ? "Stream options, futures or both."
              : null;

  useEffect(() => {
    if (invalid) return;
    const mine = ++ticket.current;
    const timer = window.setTimeout(async () => {
      setCounting(true);
      try {
        const result = await api<StreamPreview>("/streams/preview", {
          body: { draft: JSON.parse(draftKey), draft_id: selection.id, quotes: false },
        });
        if (mine !== ticket.current) return;
        setPreview(result);
        setPreviewFor(draftKey);
        setPreviewError(null);
      } catch (reason) {
        if (mine !== ticket.current) return;
        setPreviewError(reason instanceof ApiError ? reason.message : "Couldn't count the instruments.");
      } finally {
        if (mine === ticket.current) setCounting(false);
      }
    }, 400);
    return () => window.clearTimeout(timer);
  }, [draftKey, invalid, selection.id]);

  const mine = preview?.selections.find((item) => item.draft);
  const fresh = previewFor === draftKey && !invalid;
  const loads = new Map((preview?.accounts ?? []).map((account) => [account.id, account]));
  const shares = new Map((mine?.per_account ?? []).map((share) => [share.account_id, share.count]));
  const overlaps = (mine?.overlaps ?? []).filter((overlap) => overlap.id !== selection.id && overlap.count > 0);
  const check = mine?.backup ?? null;
  const unassigned = mine?.unassigned ?? 0;
  const worse = fresh && unassigned > (before?.unassigned ?? 0);

  function toggleUnderlying(item: string) {
    setUnderlyings(underlyings.includes(item) ? underlyings.filter((value) => value !== item) : [...underlyings, item]);
  }

  function setExpiry(change: Partial<Expiries>) {
    setExpiries({ ...expiries, ...change });
    setExpiriesTouched(true);
  }

  function toggleAccount(id: number) {
    setAccounts(accounts.includes(id) ? accounts.filter((value) => value !== id) : [...accounts, id]);
  }

  async function save() {
    setFailure(null);
    setFields({});
    setSaving(true);
    try {
      await api<StreamSelection>(`/streams/selections/${selection.id}`, { method: "PATCH", body: patch });
      onSaved();
    } catch (reason) {
      if (reason instanceof ApiError) {
        setFailure(reason.message);
        setFields(reason.fields);
      } else setFailure("Couldn't save the changes. Try again.");
      setSaving(false);
    }
  }

  const kindTitle = GROUPS.find((item) => item.kind === kind)?.title ?? selection.kind_name;
  const choices = catalog.kinds.find((item) => item.kind === kind)?.underlyings.map((item) => item.name) ?? [];
  const stockNames =
    kind === "stock_fo" ? (catalog.kinds.find((item) => item.kind === "stock_fo")?.underlyings ?? []).map((u) => u.name) : [];
  const futureLabel = crypto ? "PERP" : "FUT";
  const backupChoices = eligible.filter((id) => !accounts.includes(id) || id === backup);

  return (
    <section className="onboard cd-add se" aria-labelledby="se-title">
      <div className="onboard-head">
        <h2 id="se-title">Edit “{selection.name}”</h2>
      </div>
      <p className="lede">
        {selection.kind_name}
        {!selection.enabled && " · switched off"}. Saved changes reach the running stream within seconds.
      </p>

      <section className="connect-section" aria-labelledby="se-what">
        <div className="connect-head">
          <h3 id="se-what" className="connect-title">
            What it covers
          </h3>
        </div>
        {kind === "cash_equity" ? (
          <div className="source-accounts" role="group" aria-label="Stock lists">
            {universes.map((item) => (
              <button
                key={item.key}
                type="button"
                className="source-chip se-chip"
                aria-pressed={lists.includes(item.key)}
                onClick={() =>
                  setLists(lists.includes(item.key) ? lists.filter((key) => key !== item.key) : [...lists, item.key])
                }
              >
                {item.name}
                <span className="se-chip-count">{formatCount(item.count)}</span>
              </button>
            ))}
          </div>
        ) : kind === "stock_fo" ? (
          <StockPicker
            value={{ names: underlyings, all: allUnderlyings }}
            available={stockNames}
            disabled={false}
            onChange={(value) => {
              setUnderlyings(value.names);
              setAllUnderlyings(value.all);
            }}
          />
        ) : (
          <div className="source-accounts" role="group" aria-label={`${kindTitle}: markets`}>
            {[...choices, ...underlyings.filter((item) => !choices.includes(item))].map((item) => (
              <button
                key={item}
                type="button"
                className="source-chip se-chip"
                aria-pressed={underlyings.includes(item)}
                onClick={() => toggleUnderlying(item)}
              >
                {LABELS.get(item) ?? item}
                <span className="se-chip-count mono">{item}</span>
              </button>
            ))}
          </div>
        )}
        {fields.underlyings && <p className="field-error">{fields.underlyings}</p>}
        {fields.universes && <p className="field-error">{fields.universes}</p>}
        {kind !== "cash_equity" && (
          <div className="market-list">
            <div className="market-row se-rule">
              <span aria-hidden="true" />
              <span className="market-name">
                Each market
                <span className="market-meta">
                  {expiriesTouched || initial.exact ? "expiries, nearest first" : `now ${selection.option_expiry.label}`}
                </span>
              </span>
              <fieldset className="market-expiries">
                <legend className="visually-hidden">Expiries</legend>
                {kind !== "index_futures" &&
                  (crypto ? (
                    <>
                      <CountChips
                        prefix="D"
                        max={DAILY_MAX}
                        value={expiries.near}
                        label="Daily expiry"
                        onChange={(near) => setExpiry({ near })}
                      />
                      <CountChips
                        prefix="W"
                        max={DELTA_WEEKLY_MAX}
                        value={expiries.weekly}
                        label="Weekly expiry"
                        onChange={(value) => setExpiry({ weekly: value })}
                      />
                      <CountChips
                        prefix="M"
                        max={MONTHLY_MAX}
                        value={expiries.monthly}
                        label="Monthly expiry"
                        onChange={(monthly) => setExpiry({ monthly })}
                      />
                    </>
                  ) : (
                    <>
                      {weekly && (
                        <CountChips
                          prefix="W"
                          max={NEAR_MAX}
                          value={expiries.near}
                          label="Weekly expiry"
                          onChange={(near) => setExpiry({ near })}
                        />
                      )}
                      <CountChips
                        prefix="M"
                        max={MONTHLY_MAX}
                        value={expiries.monthly}
                        label="Monthly expiry"
                        onChange={(monthly) => setExpiry({ monthly })}
                      />
                    </>
                  ))}
                <button
                  type="button"
                  className="exp-chip exp-chip-future"
                  aria-pressed={futures}
                  disabled={kind === "index_futures"}
                  title={crypto ? "The perpetual future" : "Nearest future"}
                  onClick={() => setFutures(!futures)}
                >
                  {futureLabel}
                </button>
              </fieldset>
              <select
                className="market-strikes"
                aria-label="Strikes"
                value={strikes}
                disabled={!options}
                onChange={(event) => setStrikes(Number(event.target.value))}
              >
                {[...new Set([...STRIKES, strikes])]
                  .sort((a, b) => a - b)
                  .map((value) => (
                    <option key={value} value={value}>
                      {value === 0 ? "All strikes" : `ATM ±${value}`}
                    </option>
                  ))}
              </select>
            </div>
          </div>
        )}
        {kind !== "cash_equity" && (
          <label className="source-hot se-underlying">
            <input
              type="checkbox"
              className="market-check"
              checked={withUnderlying}
              onChange={(event) => setWithUnderlying(event.target.checked)}
            />
            {UNDERLYING_LABEL[kind] ?? "Include the underlying"}
          </label>
        )}
        {(fields.option_expiry || fields.strikes || fields.include_options) && (
          <p className="field-error">{fields.option_expiry ?? fields.strikes ?? fields.include_options}</p>
        )}
      </section>

      <section className="connect-section" aria-labelledby="se-from">
        <div className="connect-head">
          <h3 id="se-from" className="connect-title">
            Stream from
          </h3>
        </div>
        <p className="connect-help">
          Several accounts split the instruments between them: each instrument comes from one account, so more accounts
          add room, not copies.
        </p>
        <div className="source-accounts" role="group" aria-label="Stream from">
          {eligible.map((id) => {
            const account = byId.get(id)!;
            const on = accounts.includes(id);
            const count = fresh && on ? shares.get(id) : undefined;
            return (
              <button
                key={id}
                type="button"
                className="source-chip"
                aria-pressed={on}
                disabled={backup === id}
                title={backup === id ? "This account is the backup" : undefined}
                onClick={() => toggleAccount(id)}
              >
                <BrokerMark broker={account.broker} size="sm" />
                {account.label}
                {count !== undefined && <span className="se-chip-count">{formatCount(count)}</span>}
                {!account.logged_in && <span className="broker-chip-flag">Not logged in</span>}
              </button>
            );
          })}
        </div>
        {fields.accounts && <p className="field-error">{fields.accounts}</p>}
      </section>

      <section className="connect-section" aria-labelledby="se-backup">
        <div className="connect-head">
          <h3 id="se-backup" className="connect-title">
            Backup
          </h3>
        </div>
        <div className="se-backup">
          <span className="source-backup">
            <select
              aria-label="Backup account"
              value={backup ?? ""}
              onChange={(event) => {
                const next = event.target.value ? Number(event.target.value) : null;
                setBackup(next);
                if (next !== null) setAccounts(accounts.filter((id) => id !== next));
              }}
            >
              <option value="">No backup</option>
              {backupChoices
                .filter((id) => !(accounts.length === 1 && accounts[0] === id))
                .map((id) => (
                  <option key={id} value={id}>
                    {labelOf(id)}
                  </option>
                ))}
            </select>
          </span>
          {backup !== null && (
            <div className="se-modes" role="radiogroup" aria-label="Backup mode">
              <label className="se-mode">
                <input type="radio" name="se-mode" checked={hot} onChange={() => setHot(true)} />
                <span>
                  <strong>Hot</strong> subscribed all day, takes over within seconds. Uses its capacity all day.
                </span>
              </label>
              <label className="se-mode">
                <input type="radio" name="se-mode" checked={!hot} onChange={() => setHot(false)} />
                <span>
                  <strong>Cold</strong> connects only when a primary drops. Slower: the prices of the gap are lost.
                </span>
              </label>
            </div>
          )}
        </div>
        {backup === null && eligible.length > 1 && (
          <p className="connect-help">A backup takes over the instruments of an account that drops.</p>
        )}
        {backup !== null && fresh && check && (
          <p className={check.ok ? "connect-help" : "connect-help text-danger"} aria-live="polite">
            {check.ok
              ? `${labelOf(backup)} has room: ${formatCount(check.spare)} spare for ${formatCount(check.needed)}.`
              : `${labelOf(backup)} is short: ${formatCount(check.spare)} spare but would need ${formatCount(
                  check.needed,
                )}${check.primary_id !== null ? ` if ${labelOf(check.primary_id)} dropped` : ""}. The rest stay on their primary.`}
            {check.unavailable > 0 &&
              ` ${formatCount(check.unavailable)} aren't listed at ${labelOf(backup)} and can't move there.`}
            {!check.logged_in && ` ${labelOf(backup)} isn't logged in.`}
          </p>
        )}
        {fields.backup && <p className="field-error">{fields.backup}</p>}
        {fields.backup_account_id && <p className="field-error">{fields.backup_account_id}</p>}
      </section>

      <section className="connect-section" aria-labelledby="se-preview" aria-busy={counting || undefined}>
        <div className="connect-head">
          <h3 id="se-preview" className="connect-title">
            After saving
          </h3>
          {mine && fresh && (
            <span className="cap-summary" aria-live="polite">
              <strong>≈ {formatCount(mine.instruments)}</strong> instruments
              {counting && <span className="spinner spinner-inline" aria-hidden="true" />}
            </span>
          )}
        </div>
        {invalid ? (
          <p className="connect-help">{invalid}</p>
        ) : previewError ? (
          <p className="field-error">{previewError}</p>
        ) : !mine ? (
          <Skeleton lines={2} />
        ) : (
          <>
            <ul className="cap-list" aria-label="Instruments per account">
              {[...accounts, ...(backup !== null ? [backup] : [])].map((id) => {
                const load = loads.get(id);
                const account = byId.get(id);
                const isBackup = id === backup;
                const share = load && load.capacity ? Math.min(1, load.used / load.capacity) : 0;
                return (
                  <li key={id} className="cap-row">
                    {account ? <BrokerMark broker={account.broker} size="sm" /> : <span />}
                    <span className="cap-name">
                      {labelOf(id)}
                      <span className="market-meta">
                        {isBackup
                          ? hot
                            ? "Hot backup · subscribed all day"
                            : "Cold backup · connects when needed"
                          : `${formatCount(shares.get(id) ?? 0)} from this selection`}
                      </span>
                    </span>
                    <span className="cap-bar" aria-hidden="true">
                      <span style={{ width: `${share * 100}%` }} data-full={(load && load.used >= load.capacity) || undefined} />
                    </span>
                    <span className="cap-count">
                      {load ? `${formatCount(load.used)} / ${formatCount(load.capacity)}` : "—"}
                      <span className="market-meta">{load?.unit ?? "in use"}</span>
                    </span>
                  </li>
                );
              })}
            </ul>
            {unassigned > 0 && (
              <div className="cap-overflow" role="alert">
                <p>
                  <strong>≈ {formatCount(unassigned)} instruments don&apos;t fit</strong> on{" "}
                  {accountList(accounts, labelOf)}. Pick fewer markets or expiries, or another account.
                </p>
              </div>
            )}
            {overlaps.length > 0 && (
              <p className="connect-help">
                {overlaps
                  .slice(0, 3)
                  .map((overlap) => {
                    const other = others.find((item) => item.id === overlap.id);
                    const where = other ? ` on ${other.accounts.slice(0, 2).map(labelOf).join(", ")}` : "";
                    const more = other && other.accounts.length > 2 ? ` +${other.accounts.length - 2}` : "";
                    return `${formatCount(overlap.count)} of these are already streamed by “${overlap.name}”${where}${more}`;
                  })
                  .join("; ")}
                . An instrument in two selections streams once per account, so keep one selection per market and
                change its accounts here.
              </p>
            )}
            <MessageList
              errors={mine.errors}
              warnings={mine.warnings.filter((warning) => !(check && warning.startsWith("Backup ")))}
            />
            <p className="connect-help">
              Counted without live prices, so strikes are placed around the middle of each chain.
              {!selection.enabled && " This selection is switched off; it streams once you turn it on."}
            </p>
          </>
        )}
      </section>

      <section className="connect-section" aria-labelledby="se-name">
        <div className="field se-name">
          <label id="se-name" htmlFor="se-name-input">
            Name
          </label>
          <input
            id="se-name-input"
            value={name}
            maxLength={80}
            placeholder={autoName(draft) || selection.name}
            aria-invalid={Boolean(fields.name) || undefined}
            onChange={(event) => setName(event.target.value)}
          />
          <p className="field-hint">Leave it blank to name it after what it streams.</p>
          {fields.name && <p className="field-error">{fields.name}</p>}
        </div>
      </section>

      {failure && <FormAlert>{failure}</FormAlert>}
      <div className="connect-actions">
        <p className="connect-footnote">
          Changes apply within seconds of saving: new instruments start, removed ones stop, and moves between accounts
          or backups keep each running candle. Strikes already streaming stay for the day, even outside a narrower window.
        </p>
        <Button variant="ghost" onClick={onClose} disabled={saving}>
          Cancel
        </Button>
        <Button
          variant="primary"
          onClick={save}
          busy={saving}
          busyLabel="Saving…"
          disabled={!dirty || invalid !== null || worse}
        >
          Save changes
        </Button>
      </div>
    </section>
  );
}
