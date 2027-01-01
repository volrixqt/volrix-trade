export type User = { email: string; created_at: string };

export type LoginReply = User & { two_factor_required: boolean; challenge: string | null };

export type TwoFactorStatus = { enabled: boolean; enabled_at: string | null; recovery_codes_left: number };

export type TwoFactorSetup = { secret: string; otpauth_url: string; expires_in: number };

export type SignInSession = {
  id: string;
  current: boolean;
  device: string;
  user_agent: string;
  ip: string;
  two_factor: boolean;
  created_at: string;
  last_seen_at: string;
  expires_at: string;
};

export type BrokerField = {
  key: string;
  label: string;
  group: "app" | "auto_login";
  secret: boolean;
  help: string;
  placeholder: string;
};

export type LoginMethod = {
  id: string;
  name: string;
  summary: string;
  console_help: string;
  auto_login_help: string;
  fields: string[];
  redirect_login: boolean;
  code_login: boolean;
};

export type CodeChallenge = {
  request_id: string;
  method: string;
  methods: { id: string; label: string; hint: string; sent: boolean }[];
};

export type Broker = {
  id: string;
  name: string;
  fields: BrokerField[];
  console_url: string;
  console_help: string;
  redirect_help: string;
  redirect_url: string;
  redirect_login: boolean;
  test_orders: boolean;
  auto_login_help: string;
  default_test_symbol: string;
  simulated: boolean;
  stream: BrokerStream | null;
  login_methods: LoginMethod[];
};

export type BrokerStream = {
  connections: number;
  per_connection: number;
  total: number;
  unit: string;
  verified: boolean;
  recommended: boolean;
  caution: string;
  oi: OiState;
  mcx: boolean;
};

export function streamFlag(stream: BrokerStream | null): string | null {
  if (!stream) return null;
  if (!stream.mcx) return "Crypto";
  if (stream.oi === "no") return "No OI";
  if (!stream.recommended) return "Backup";
  return null;
}

export type SessionStatus = "active" | "expired" | "logged_out";

export type ScheduledLoginStatus = "ok" | "skipped" | "failed" | "retrying";

export type ScheduledLogin = {
  next_run: string | null;
  last_date: string | null;
  last_at: string | null;
  last_status: ScheduledLoginStatus | null;
  last_message: string | null;
};

export type ProxyType = "http" | "https" | "socks5";

export type StaticIpBrief = {
  id: number;
  label: string;
  type: ProxyType;
  host: string;
  port: number;
  exit_ip: string | null;
  last_checked_at: string | null;
  last_latency_ms: number | null;
  last_error: string | null;
};

export type StaticIpUser = {
  id: number;
  label: string;
  broker: string;
  broker_name: string;
};

export type StaticIp = StaticIpBrief & {
  username: string | null;
  password_set: boolean;
  token_set: boolean;
  accounts: StaticIpUser[];
  created_at: string;
  updated_at: string;
};

export type Account = {
  id: number;
  broker: string;
  broker_name: string;
  label: string;
  static_ip_id: number | null;
  static_ip: StaticIpBrief | null;
  server_ip: string | null;
  login_method: string | null;
  redirect_login: boolean;
  code_login: boolean;
  auto_login_enabled: boolean;
  auto_login_time: string;
  scheduled_login: ScheduledLogin;
  credentials_set: Record<string, boolean>;
  credentials_error: string | null;
  client_id: string | null;
  user_name: string | null;
  session: {
    status: SessionStatus;
    expires_at: string | null;
    last_login_at: string | null;
  };
  last_error: string | null;
  disabled: boolean;
  limit_hit: LimitHit | null;
  leverage: Record<string, string>;
  redirect_url: string;
  created_at: string;
  updated_at: string;
};

export type LimitHit = {
  kind: "max_loss" | "max_profit";
  day: string;
  at: string;
  pnl: number;
  limit: number;
  moved: boolean;
  currency: string;
  count_from: CountFrom;
};

export type CountFrom = "today" | "entry";

export type AccountLimits = {
  account_id: number;
  currency: string;
  max_loss: number | null;
  max_profit: number | null;
  count_from: CountFrom;
  today_stop: number | null;
  today_target: number | null;
  pnl: number | null;
  pnl_today: number | null;
  pnl_entry: number | null;
  estimated: string[];
  watching: boolean;
  hit: LimitHit | null;
  closing: boolean;
  not_closed: string[];
};

export type LeverageProduct = {
  symbol: string;
  product_id: number | null;
  setting: string | null;
  current: string | null;
  order_margin: string | null;
  minimum: string;
  maximum: string | null;
  high: boolean;
  error: string | null;
};

export type AccountLeverage = {
  account_id: number;
  high_above: string;
  products: LeverageProduct[];
};

export type FundsFigures = {
  available_margin: string | null;
  used_margin: string | null;
  cash: string | null;
  collateral: string | null;
};

export type FundsRow = FundsFigures & {
  segment: string;
  currency: string;
  inr?: (FundsFigures & { rate: string }) | null;
};

export type FundsSettings = {
  delta_currency: "INR" | "USD";
  usd_inr: string;
};

export type AccountFunds = {
  account_id: number;
  label: string;
  broker: string;
  broker_name: string;
  client_id: string | null;
  state: "ok" | "logged_out" | "expired" | "error";
  rows: FundsRow[];
  note: string | null;
  error: string | null;
  failure?: Failure | null;
  said?: string | null;
  fetched_at: string;
  stale?: boolean;
  read_at?: string | null;
};

export type OrderState = "pending" | "filled" | "cancelled" | "rejected" | "unknown";

export type TestOrder = {
  id: number;
  account_id: number;
  broker_order_id: string;
  exchange_order_id: string | null;
  symbol: string;
  exchange: string;
  quantity: number;
  price: string;
  after_market: boolean;
  state: OrderState;
  broker_status: string | null;
  message: string | null;
  placed_at: string;
  updated_at: string;
};

export type TestOrderPreview = {
  symbol: string;
  exchange: string;
  last_price: string | null;
  suggested_price: string | null;
  market_open: boolean;
  after_market: boolean;
  market_note: string;
  next_open: string | null;
  max_price: string;
};

export type InstrumentSourceStatus = {
  source: string;
  name: string;
  role: "primary" | "broker";
  has_account: boolean;
  up_to_date: boolean;
  files_date: string | null;
  last_success_at: string | null;
  last_attempt_at: string | null;
  row_count: number | null;
  source_rows: number | null;
  raw_bytes: number | null;
  gzip_bytes: number | null;
  parquet_bytes: number | null;
  new_count: number | null;
  expired_count: number | null;
  renamed_count: number | null;
  mismatch_count: number | null;
  duration_ms: number | null;
  last_error: string | null;
  last_error_at: string | null;
};

export type InstrumentStatus = {
  running: boolean;
  running_since: string | null;
  running_sources: string[];
  today: string;
  current_date: string | null;
  instrument_count: number | null;
  sources: InstrumentSourceStatus[];
};

export type BrokerSymbol = {
  symbol: string;
  token: string;
  exchange: string;
  lot_size: number | null;
  freeze_qty: number | null;
  qty_multiplier: number | null;
};

export type Instrument = {
  key: string;
  segment: string;
  exchange: string;
  token: number;
  symbol: string;
  name: string;
  display_name: string;
  instrument_type: "EQ" | "FUT" | "CE" | "PE" | "INDEX";
  series: string | null;
  expiry: string | null;
  strike: string | null;
  tick_size: string | null;
  lot_size: number;
  freeze_qty: number | null;
  max_order_qty: number | null;
  tradable: boolean;
  brokers: Record<string, BrokerSymbol | null>;
  contract?: DeltaContract | null;
};

export type DeltaContract = {
  contract_type: string;
  underlying: string;
  contract_value: string | null;
  contract_unit: string | null;
  quoting_asset: string | null;
  settling_asset: string | null;
  notional_type: string | null;
  trading_status: string | null;
  settlement_time: string | null;
};

export type InstrumentSearch = {
  date: string;
  brokers: string[];
  results: Instrument[];
  truncated: boolean;
};

export type OrderStatus = "PENDING" | "EXECUTED" | "CANCELLED" | "REJECTED";

export type OrderSide = "BUY" | "SELL";
export type OrderType = "MARKET" | "LIMIT" | "SL" | "SL_M";
export type OrderProduct = "INTRADAY" | "DELIVERY" | "CARRYFORWARD" | "MTF";
export type OrderValidity = "DAY" | "IOC";

export type Order = {
  intent_id: string;
  strategy_id: string | null;
  source: "manual" | "strategy";
  account_id: number;
  account_label: string | null;
  broker: string;
  instrument: string;
  instrument_name: string | null;
  broker_symbol: string | null;
  segment: string;
  expiry: string | null;
  lot_size: number | null;
  quantity_unit: "lots" | "shares";
  side: OrderSide;
  quantity: number;
  order_type: OrderType;
  product: OrderProduct;
  validity: OrderValidity;
  price: string | null;
  trigger_price: string | null;
  reference_price?: string | null;
  sent_order_type?: OrderType | null;
  sent_price?: string | null;
  protection?: string | null;
  after_market: boolean;
  max_child_qty: number | null;
  leverage: string | null;
  status: OrderStatus;
  final: boolean;
  filled_qty: number;
  pending_qty: number;
  average_price: string | null;
  broker_status: string | null;
  reason: string | null;
  error?: Failure | null;
  said?: string | null;
  unconfirmed?: boolean;
  children_count: number;
  created_at: string;
  updated_at: string;
};

export type Trade = {
  trade_id: string;
  broker_order_id: string | null;
  exchange_order_id: string | null;
  quantity: number;
  broker_quantity: number;
  price: string;
  at: string;
};

export type ChildOrder = {
  client_id: string;
  seq: number;
  quantity: number;
  broker_quantity: number;
  price: string | null;
  trigger_price: string | null;
  status: OrderStatus;
  filled_qty: number;
  pending_qty: number;
  cancelled_qty: number;
  average_price: string | null;
  broker_order_id: string | null;
  exchange_order_id: string | null;
  broker_status: string | null;
  reason: string | null;
  error?: Failure | null;
  said?: string | null;
  placed_at: string | null;
  exchange_at: string | null;
  updated_at: string;
  order_type: string;
  protection?: string | null;
  modifications: number;
  trades: Trade[];
};

export type ModifyOutcome =
  "REQUESTED" | "QUEUED" | "MODIFIED" | "REJECTED" | "SKIPPED" | "CONFIRMED" | "NOT_CONFIRMED" | "PARTIAL";

export type OrderEvent = {
  at: string;
  client_id: string | null;
  kind: "status" | "rate_limit" | "modify" | "leverage" | "note";
  status: string | null;
  broker_status: string | null;
  filled_qty: number | null;
  average_price: string | null;
  message: string | null;
};

export type OrderDetail = Order & {
  children: ChildOrder[];
  events: OrderEvent[];
};

export type PlaceOrder = {
  account_id: number;
  instrument: string;
  side: OrderSide;
  quantity: number;
  order_type: OrderType;
  product: OrderProduct;
  validity: OrderValidity;
  price: string | null;
  trigger_price: string | null;
  after_market: boolean;
  max_child_qty?: number | null;
  confirm_quantity?: boolean;
  intent_id?: string;
};

export type ModifyOrder = {
  order_type: Exclude<OrderType, "MARKET">;
  price: string | null;
  trigger_price: string | null;
};

export type UpdateLevel = "info" | "warning" | "error" | "critical";

export type TelegramDelivery = {
  status: "pending" | "sent" | "failed" | "skipped" | null;
  sent_at: string | null;
  error: string | null;
};

export type Update = {
  id: number;
  created_at: string;
  level: UpdateLevel;
  category: string;
  title: string;
  message: string;
  account_id: number | null;
  account_label: string | null;
  intent_id: string | null;
  repeats: number;
  last_seen_at: string | null;
  read_at: string | null;
  telegram: TelegramDelivery;
};

export type UpdatePage = { items: Update[]; next_before: number | null };

export type UnreadCount = { count: number; highest_level: UpdateLevel | null };

export type TelegramSettings = {
  bot_token_set: boolean;
  bot_token_error: string | null;
  chat_id: string;
  levels: UpdateLevel[];
  enabled: boolean;
  control: TelegramControl;
  control_users: string[];
  control_state: "off" | "starting" | "listening" | "error";
  control_error: string | null;
};

export type TelegramControl = "off" | "read" | "act";

export type TelegramChat = { id: string; type: string; name: string };

export type BrokerReply = {
  id: string;
  http_status: number | null;
  code: string | null;
  message: string | null;
};

export type Failure = {
  kind: string;
  broker: BrokerReply | null;
  said?: string;
  fields?: Record<string, string>;
};

type Envelope = {
  status: "success" | "partial" | "error";
  message: string | null;
  data: unknown;
  error: Failure | null;
};

function isEnvelope(data: unknown): data is Envelope {
  if (!data || typeof data !== "object" || Array.isArray(data)) return false;
  const value = data as Record<string, unknown>;
  return (
    "data" in value &&
    "error" in value &&
    (value.status === "success" || value.status === "partial" || value.status === "error")
  );
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly fields: Record<string, string> = {},
    readonly data: unknown = null,
    readonly failure: Failure | null = null,
  ) {
    super(message);
  }

  /** The message without the broker's own words, which are in `failure.said`. */
  get summary(): string {
    const said = this.failure?.said;
    return said && this.message.endsWith(said) ? this.message.slice(0, -said.length).trim() : this.message;
  }
}

export function toApiError(error: unknown, fallback = "Something went wrong. Try again."): ApiError {
  return error instanceof ApiError ? error : new ApiError(0, fallback);
}

export async function api<T>(path: string, init: { method?: string; body?: unknown } = {}): Promise<T> {
  const hasBody = init.body !== undefined;
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method: init.method ?? (hasBody ? "POST" : "GET"),
      headers: hasBody ? { "content-type": "application/json" } : undefined,
      body: hasBody ? JSON.stringify(init.body) : undefined,
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, "Can't reach Volrix. Check your connection and that the app is running.");
  }
  if (response.status === 401 && !path.startsWith("/auth/") && !path.startsWith("/setup")) {
    const here = `${window.location.pathname}${window.location.search}`;
    window.location.assign(here === "/" ? "/login" : `/login?next=${encodeURIComponent(here)}`);
  }
  if (response.status === 204) return undefined as T;
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const message =
      typeof data?.message === "string"
        ? data.message
        : typeof data?.detail === "string"
          ? data.detail
          : response.status >= 500
            ? "The Volrix backend isn't responding. Try again in a moment."
            : `Request failed (${response.status}).`;
    const failure: Failure | null = data?.error && typeof data.error === "object" ? data.error : null;
    const said = failure?.said;
    throw new ApiError(
      response.status,
      said ? `${message} ${said}` : message,
      data?.fields ?? {},
      data,
      failure,
    );
  }
  return (isEnvelope(data) ? data.data : data) as T;
}

export type StreamKind =
  "index_options" | "index_futures" | "stock_fo" | "cash_equity" | "commodities" | "delta_crypto";
export type OiState = "yes" | "no" | "unverified";
export type ExpiryRuleName = "nearest" | "monthly" | "next_monthly" | "nearest_plus_monthly" | "nearest_and_monthly";
export type ExpiryRule = {
  rule: ExpiryRuleName;
  count: number;
  monthly?: number;
  weekly?: number;
};

export type StreamUnderlying = {
  name: string;
  segment: string;
  lot_size: number | null;
  nearest_expiry: string | null;
  options: boolean;
  futures: boolean;
  volrix?: boolean;
};

export type StreamLimits = {
  broker: string;
  name: string;
  connections: number;
  per_connection: number;
  total: number;
  unit: string;
  verified: boolean;
  oi: Record<string, OiState>;
  note: string;
  sources: string[];
  recommended: boolean;
  caution: string;
};

export type StreamAccount = {
  id: number;
  label: string;
  broker: string;
  broker_name: string;
  logged_in: boolean;
  capacity: number;
  verified: boolean;
  no_oi: string[];
  oi_unverified: string[];
  recommended: boolean;
  caution: string;
};

export type UnstreamableAccount = {
  id: number;
  label: string;
  broker: string;
  broker_name: string;
  reason: string;
};

export type StreamCatalog = {
  date: string | null;
  kinds: {
    kind: StreamKind;
    name: string;
    description: string;
    underlyings: StreamUnderlying[];
  }[];
  rules: { rule: ExpiryRuleName; label: string; takes_count: boolean }[];
  defaults: {
    strikes: number;
    option_expiry: ExpiryRule;
    future_expiry: ExpiryRule;
  };
  max_strikes: number;
  brokers: StreamLimits[];
  accounts: StreamAccount[];
  unstreamable: UnstreamableAccount[];
};

export type StreamSelectionInput = {
  name: string;
  kind: StreamKind;
  enabled: boolean;
  underlyings: string[];
  all_underlyings: boolean;
  universes: string[];
  include_options: boolean;
  option_expiry: ExpiryRule;
  include_futures: boolean;
  future_expiry: ExpiryRule;
  strikes: number;
  all_strikes?: boolean;
  include_underlying: boolean;
  accounts: number[];
  backup_account_id: number | null;
  hot_backup: boolean;
};

export type StreamSelection = Omit<StreamSelectionInput, "option_expiry" | "future_expiry"> & {
  id: number;
  kind_name: string;
  position: number;
  option_expiry: ExpiryRule & { label: string };
  future_expiry: ExpiryRule & { label: string };
  created_at: string;
  updated_at: string;
};

export type StreamUniverse = {
  key: string;
  name: string;
  kind: "index" | "fo" | "custom";
  source: string | null;
  count: number;
  mapped: number | null;
  fetched_at: string | null;
  last_attempt_at: string | null;
  last_error: string | null;
};

export type StreamUniverseDetail = StreamUniverse & {
  members: { symbol: string; key: string | null; name: string | null }[];
};

export type StreamUniverses = { running: boolean; items: StreamUniverse[] };

export type ExpiryPreview = {
  expiry: string;
  monthly: boolean;
  atm: string | null;
  reference: string | null;
  price: string | null;
  strikes: number;
  below: number;
  above: number;
  instruments: number;
  estimated: boolean;
};

export type UnderlyingPreview = {
  name: string;
  segment: string;
  reference: string | null;
  price: string | null;
  quoted_by: number | null;
  expiries: ExpiryPreview[];
  futures: string[];
  greeks_futures: string[];
  instruments: number;
  estimated: boolean;
  perpetual: string | null;
};

export type BackupPreview = {
  account_id: number;
  primary_id: number | null;
  needed: number;
  spare: number;
  unavailable: number;
  ok: boolean;
  logged_in: boolean;
};

export type SelectionPreview = {
  id: number | null;
  draft: boolean;
  name: string;
  kind: StreamKind;
  enabled: boolean;
  listed: number;
  instruments: number;
  duplicates: number;
  shared: number;
  deduplicated: number;
  per_account: { account_id: number; count: number }[];
  unassigned: number;
  unavailable: number;
  unavailable_by?: Record<string, number>;
  unlisted?: UnlistedGroup[];
  listed_by?: Record<string, number>;
  unavailable_listed_by?: Record<string, number>;
  trimmed?: number;
  trimmed_by?: Record<string, number>;
  kept?: Record<string, number>;
  greeks_added: number;
  estimated: boolean;
  underlyings: UnderlyingPreview[];
  backup: BackupPreview | null;
  warnings: string[];
  errors: string[];
  overlaps?: SelectionOverlap[];
};

export type UnlistedGroup = {
  name: string;
  expiry: string | null;
  kind: "options" | "futures" | "other";
  count: number;
  low: string | null;
  high: string | null;
  nearest: number | null;
};

export type SelectionOverlap = { id: number | null; name: string; count: number };

export type AccountPreview = {
  id: number;
  label: string;
  broker: string;
  broker_name: string;
  logged_in: boolean;
  instruments: number;
  used: number;
  capacity: number;
  per_connection: number;
  connections: number;
  max_connections: number;
  unit: string;
  verified: boolean;
  oi: Record<string, OiState>;
  no_oi: string[];
  oi_unverified: string[];
  segments: Record<string, number>;
  samples: { key: string; symbol: string; selection: string }[];
  hot_backup: number;
  hot_instruments: number;
};

export type StreamPreview = {
  date: string;
  trading_days: Record<string, string>;
  live: boolean;
  totals: {
    listed: number;
    streamed: number;
    deduplicated: number;
    unassigned: number;
    greeks_added: number;
    estimated: boolean;
  };
  selections: SelectionPreview[];
  accounts: AccountPreview[];
  quotes: {
    key: string;
    underlying: string;
    price: string;
    account_id: number;
    broker: string;
  }[];
  warnings: string[];
  always_on?: AlwaysOnPreview;
};

export type MarketSegment = "NSE_EQ" | "NSE_FO" | "BSE_FO" | "MCX_FO" | "BSE_EQ";
export type CalendarSource = "default" | "volrix" | "override";
export type OverrideAction = "close" | "open" | "hours";

export type MarketSession = { name: string; start: string; end: string };

export type MarketDay = {
  segment: MarketSegment;
  date: string;
  open: boolean;
  sessions: MarketSession[];
  pre_open: MarketSession | null;
  source: CalendarSource;
  titles: string[];
  notes: string[];
  specials: string[];
  override_id: number | null;
};

export type TradingDay = {
  date: string;
  weekday: string;
  source: CalendarSource;
  segments: Partial<Record<MarketSegment, MarketDay>>;
  entry: boolean;
  changed: boolean;
  reason: string | null;
};

export type ClosedDay = {
  date: string;
  weekday: string;
  reason: string;
  specials: string[];
  changed: boolean;
};

export type TradingDays = {
  start: string;
  end: string;
  segments: MarketSegment[];
  days: TradingDay[];
  closed: ClosedDay[];
};

export type DayChangeKind = "calendar" | OverrideAction;

export type SegmentDayChange = {
  segment: MarketSegment;
  name: string;
  calendar: MarketDay;
  now: MarketDay;
  change: DayChangeKind;
  defaults: MarketSession[];
};

export type DayChange = {
  date: string;
  weekday: string;
  editable: boolean;
  reason: string | null;
  segments: SegmentDayChange[];
};

export type DayChangeInput = {
  segments: Partial<Record<MarketSegment, { change: DayChangeKind; sessions: { start: string; end: string }[] }>>;
  reason: string;
};

export type DefaultHours = {
  date: string;
  segments: Partial<Record<MarketSegment, MarketSession[]>>;
};

export type TradingDayInput = {
  date: string;
  segments: Partial<Record<MarketSegment, { start: string; end: string }[]>>;
  reason: string;
};

export type MarketOverride = {
  id: number;
  date: string;
  segments: MarketSegment[];
  action: OverrideAction;
  sessions: MarketSession[];
  reason: string;
  created_by: string;
  created_at: string | null;
  updated_at: string | null;
};

export type MarketOverrideInput = {
  date: string;
  segments: MarketSegment[];
  action: OverrideAction;
  sessions: { start: string; end: string }[];
  reason: string;
};

export type CalendarSync = {
  running: boolean;
  last_success_at: string | null;
  last_attempt_at: string | null;
  last_error: string | null;
  window_start: string | null;
  window_end: string | null;
  events: number | null;
  mapped: number | null;
};

export type SegmentNow = {
  segment: MarketSegment;
  open: boolean;
  session: MarketSession | null;
  closes_at: string | null;
  next_open: string | null;
};

export type MarketCalendar = {
  today: string;
  start: string;
  segments: { key: MarketSegment; name: string }[];
  days: {
    date: string;
    weekday: string;
    today: boolean;
    segments: Record<string, MarketDay>;
    auto_login: { logins: number; skipped: number } | null;
  }[];
  now: SegmentNow[];
  overrides: MarketOverride[];
  sync: CalendarSync;
  mcx_close_today: string;
};

export type HoursTemplate = {
  name: string;
  start: string;
  end: string | null;
  auto_close: boolean;
};

export type SegmentHours = {
  segment: MarketSegment;
  name: string;
  pre_open: MarketSession | null;
  sessions: HoursTemplate[];
  default: {
    segment: MarketSegment;
    pre_open: MarketSession | null;
    sessions: HoursTemplate[];
  };
};

export type MarketHours = {
  segments: SegmentHours[];
  mcx_close_today: string;
  us_dst_today: boolean;
};

export type ScheduleJob = {
  key: string;
  label: string;
  description: string;
  time: string;
  default: string;
  next_run: string | null;
};

export type Schedules = {
  jobs: ScheduleJob[];
  scheduler: {
    reachable: boolean;
    times: Record<string, string>;
    in_sync: boolean;
  };
};

export type MarketDataSettings = {
  keep_candles: boolean;
  tick_days: number;
  open_interest: boolean;
  greeks: boolean;
  stale_seconds: number;
  stable_seconds: number;
  history: boolean;
  history_equity_days: number;
  history_option_days: number;
  history_accounts: number[];
  history_split: boolean;
};

export type PositionCheckSettings = {
  enabled: boolean;
  every_seconds: number;
  reads: number;
  settle_seconds: number;
  max_age_seconds: number;
  unreadable_reads: number;
};

export type TelemetrySettings = {
  enabled: boolean;
  instance_id: string | null;
  endpoint: string;
  docs_url: string;
  pending: number;
  last_sent_at: string | null;
  problem: string | null;
  report: { kind: "sent" | "pending"; body: string; at: string | null } | null;
  install_count: { enabled: boolean; id: string | null; endpoint: string; last_sent_at: string | null };
};

export type StreamConnection = {
  name: string;
  account_id: number;
  label: string;
  broker: string;
  index: number;
  state: string;
  instruments: number;
  capacity: number;
  active: number;
  standby: number;
  ticks: number;
  ticks_per_s: number;
  last_tick_age: number | null;
  connected_for: number | null;
  reconnects: number;
  queued: number;
  waits: number;
  error: string | null;
};

export type StreamSwitch = {
  at: string;
  kind: "failover" | "failback";
  from: number;
  to: number;
  from_label: string;
  to_label: string;
  reason: string;
  instruments: number;
  sample: string;
};

export type QueueStatus = {
  queued: number;
  unit: "items" | "bytes";
  high_water: number;
  oldest_ms: number;
  worst_ms: number;
  behind: boolean;
  waits: number;
  done?: number;
  errors?: number;
};

export type StreamStatus = {
  at: string;
  state: "idle" | "starting" | "streaming" | "stopping" | "error";
  running: boolean;
  message: string | null;
  mode: "auto" | "start" | "stop";
  manual_until: string | null;
  schedule: { open: boolean; next_change: string | null; segments: string[] };
  started_at: string | null;
  plan: {
    day: string;
    built_at: string;
    instruments: number;
    segments: string[];
    warnings: string[];
    errors: string[];
    with_backup: number;
    hot_backup: number;
  } | null;
  settings: MarketDataSettings;
  greeks_enabled: boolean;
  open_interest: boolean;
  connections: StreamConnection[];
  ticks_per_s: number;
  hub: {
    instruments: number;
    unplaced: number;
    hot_unplaced?: number;
    unmovable?: number;
    on_backup: number;
    active_by_account: Record<string, number>;
    counters: Record<string, number>;
    candles: {
      trades: number;
      baselines: number;
      late: number;
      out_of_session: number;
      closed: number;
      running: number;
    };
    queues: Record<string, QueueStatus>;
    switches: StreamSwitch[];
    backfills?: BackfillRequest[];
  };
};

export type GreeksStatus = {
  state: "off" | "no_instruments" | "warming" | "catching_up" | "ready";
  enabled: boolean;
  message: string | null;
  catalog: {
    day: string | null;
    contracts?: number;
    chains?: number;
    with_forward?: number;
  };
  last_minute: number | null;
  counters: {
    minutes: number;
    rows: number;
    valid: number;
    dropped: number;
    errors: number;
  };
  timing: {
    last_ms: number;
    max_ms: number;
    delay_ms: number | null;
    last_rows: number;
  };
};

export type BackfillRequest = {
  reason: string;
  at: string;
  keys: number;
  from: number;
  to: number;
};

export type BackfillRun = {
  id: string;
  reason: string;
  day?: string;
  state: "done" | "failed" | "stopped" | "skipped" | string;
  started_at: string | null;
  finished_at: string | null;
  seconds?: number;
  requested?: number;
  items?: number;
  done?: number;
  failed?: number;
  rows?: number;
  fetched?: number;
  filled?: number;
  replaced?: number;
  windows?: Record<string, [number, number]>;
  skipped_reasons?: Record<string, number>;
  errors?: { key: string; symbol: string; message: string }[];
  message?: string | null;
};

export type BackfillService = {
  state: "idle" | "waiting" | "planning" | "fetching" | string;
  current:
    | (Partial<HistoryServiceStatus> & {
        id: string;
        reason: string;
        requested: number;
        to: number | null;
        filled?: number;
        replaced?: number;
        fetched?: number;
      })
    | null;
  queued: number;
  last: BackfillRun[];
};

export type StreamLive = {
  reachable: boolean;
  status: StreamStatus | null;
  greeks?: GreeksStatus | null;
  backfills?: BackfillRun[];
};

export type LiveInstrument = {
  key: string;
  symbol: string;
  primary: number;
  backup: number | null;
  hot: boolean;
  active: number;
  active_label: string;
  on_backup: boolean;
  reason: string;
  last_tick_age: number | null;
};

export type LiveCandle = {
  key: string;
  minute: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  oi: number | null;
  ticks: number;
  source: string;
  final: boolean;
  backfilled?: boolean;
  greeks?: LiveGreeks | null;
};

export type LiveGreeks = {
  key: string;
  minute: number;
  iv: number | null;
  delta: number | null;
  gamma: number | null;
  theta: number | null;
  vega: number | null;
  forward: number | null;
  tte: number | null;
  model: "lbr" | "mcx";
  forward_source: "none" | "parity" | "alternate" | "carried" | "fallback" | "future" | "index";
};

export type LiveCandles = {
  key: string;
  day: string;
  closed: LiveCandle[];
};

export type NotFilledThen = "market" | "cancel" | "keep";
export type RetryAs = "same" | "market";
export type GiveUp = "skip" | "exit_leg" | "stop_account" | "squareoff_account" | "alert";
export type OrderRetry = {
  retries: number;
  after: number;
  as: RetryAs;
  then: GiveUp;
};

export type OrderStyle = {
  type: "MARKET" | "LIMIT";
  buffer: number;
  buffer_type: "%" | "pts";
  delay: number;
  not_filled: {
    after: number;
    reprice: number;
    then: NotFilledThen;
    chase?: number;
    chase_type?: OrderStyle["buffer_type"];
  };
  rejected: OrderRetry;
  cancelled: OrderRetry;
};

export type StopOrderSettings = {
  enabled: boolean;
};

export type LegOrderStyle = Pick<OrderStyle, "type" | "buffer" | "buffer_type"> &
  Partial<Omit<OrderStyle, "type" | "buffer" | "buffer_type">> & {
    timeout?: number;
  };

export type StrategyMode = "paper" | "live";
export type StrategyKind = "paper" | "live" | "live_paper" | "none";
export type StrategyProduct = "auto" | "INTRADAY" | "CARRYFORWARD" | "DELIVERY";
export type TradingDaysBy = "all" | "days" | "dte";

export type StrategyParams = {
  symbol: string;
  symbols?: string[];
  segment?: string | null;
  timeframe: number;
  intraday: boolean;
  sl_on_high_low: boolean;
  wt_on_pos: boolean;
  trading_days_by: TradingDaysBy;
  trading_days: number[];
  wait_for_greeks: boolean;
  extra?: Record<string, unknown>;
};

export type StrategyExecutionIn = {
  product: StrategyProduct;
  entry_order: OrderStyle;
  exit_order: OrderStyle;
  sl_order: StopOrderSettings;
  levels_check: LevelsCheck;
  levels_from: LevelsFrom;
  hedge_first?: boolean;
};

export type StrategyExecution = StrategyExecutionIn & { mode: StrategyMode };

export type LevelsFrom = "close" | "fill";

export type LevelsCheck = "close" | "tick" | "broker";

export type StrategyAccountIn = {
  account_id: number;
  multiplier: number;
  leverage?: string | null;
  enabled: boolean;
};

export type StrategyIn = {
  name: string;
  description?: string;
  code: string;
  class_name?: string | null;
  params: StrategyParams;
  execution: StrategyExecutionIn;
  accounts: StrategyAccountIn[];
  autorun?: boolean;
};

export type StrategyState = "starting" | "running" | "waiting" | "stopping" | "stopped" | "finished" | "crashed";

export type StrategyAccount = {
  account_id: number;
  label: string;
  broker: string;
  multiplier: number;
  leverage: string | null;
  enabled: boolean;
  connected: boolean;
};

export type StrategyOut = Omit<StrategyIn, "code" | "accounts" | "execution"> & {
  id: number;
  execution: StrategyExecution;
  kind: StrategyKind;
  state: string;
  state_message: string | null;
  desired_state: "running" | "stopped";
  autorun: boolean;
  next_session: { start: string; end: string } | null;
  run_id: string | null;
  last_candle: string | null;
  started_at: string | null;
  stopped_at: string | null;
  created_at: string;
  updated_at: string;
  accounts: StrategyAccount[];
  check: {
    ok: boolean;
    class_name: string | null;
    errors: string[];
    warnings: string[];
  };
  legs: { open: number; waiting: number; attention: number };
  currency: "INR" | "USD";
  pnl: StrategyPnl;
  pnl_usd: StrategyPnl | null;
};

export type StrategyPnl = {
  open: number | null;
  booked: number;
  total: number | null;
};

export type StrategyDetail = StrategyOut & { code: string };

export type StrategyCodeCheck = {
  ok: boolean;
  class_name: string | null;
  classes: string[];
  errors: string[];
  warnings: string[];
  detected: {
    class_name?: string;
    symbol?: string;
    symbols?: string[];
    multi?: boolean;
    timeframe?: number;
    intraday?: boolean;
    sl_on_high_low?: boolean;
  };
  outline?: StrategyOutline;
};

export type OutlineInput = {
  name: string;
  required: boolean;
  default: unknown;
  kind: "bool" | "int" | "float" | "str" | "json";
  expression?: string;
};

export type OutlineAmount = {
  value?: number;
  input?: string;
  times?: number;
  lot_sizes?: number;
  expression?: string;
} | null;

export type OutlineLeg = {
  line: number;
  call: string;
  kind: "leg" | "order";
  method: string;
  repeated: boolean;
  name: string | null;
  remark: string | null;
  side: string[] | null;
  option_type: string[] | null;
  segment: string | null;
  lots: OutlineAmount;
  qty: OutlineAmount;
  trail: { on?: string; x?: number | null; y?: number | null; expression?: string } | null;
  symbol?: string | null;
};

export type StrategyOutline = { class_name: string | null; inputs: OutlineInput[]; legs: OutlineLeg[]; init: boolean };

export type StrategyServices = {
  strategy: { reachable: boolean; runs: number | unknown[] | null };
  legs: {
    reachable: boolean;
    legs: number | null;
    open: number | null;
    attention: number | null;
    last_tick_ms: number | null;
  };
};

export type RunOut = {
  run_id: string;
  mode: string;
  state: string;
  message: string | null;
  started_at: string;
  ended_at: string | null;
};

export type StrategyLogLevel = "info" | "warning" | "error" | "print";

export type StrategyLogLine = {
  id: number;
  at: string;
  level: StrategyLogLevel;
  text: string;
  run_id: string | null;
};

export type StrategyLogs = { lines: StrategyLogLine[]; last_id: number | null };

export type LegState = "WT" | "AP" | "NP" | "DONE";
export type LegPhase = "waiting" | "entering" | "open" | "exiting" | "closed" | "failed" | "attention";
export type LegExitReason =
  "sl" | "target" | "strategy" | "manual" | "squareoff" | "expiry" | "session" | "rejected" | "cancelled";

export type SlRule = { SLon: string; SLvalue: number };
export type TargetRule = { targetOn: string; targetValue: number };

export type LegSl = {
  isSL: boolean;
  SLon?: string;
  SLvalue?: number;
  SLs?: SlRule[];
};
export type LegTarget = {
  isTarget: boolean;
  targetOn?: string;
  targetValue?: number;
  targets?: TargetRule[];
};
export type LegTrail = {
  isTrailSL: boolean;
  trailSLon?: "val" | "%";
  trailSL_X?: number;
  trailSL_Y?: number;
};
export type LegWait = { isWT: boolean; wtOn?: string; wtVal?: number };
export type LegReentry = {
  isReEntry: boolean;
  reEntryOn?: string;
  reEntryVal?: number;
  reEntryMaxNo?: number;
};

export type LegLevel = {
  type: string;
  value: number;
  checkOn: "hl" | "close";
  isSpot: boolean;
};

export type LegOrder = {
  intent_id: string;
  kind: "entry" | "exit" | "stop";
  side: OrderSide;
  lots: number;
  order_type: string;
  price: number | null;
  status: string;
  final: boolean;
  filled: number;
  average_price: number | null;
  reason: string | null;
  sent_at: string | null;
  updated_at: string | null;
  send_at?: string | number | null;
  attempt?: number;
  modifies?: number;
  trigger_price?: number | null;
  protection?: number | null;
  band?: number | null;
};

export type LegStopState = "none" | "placing" | "working" | "chasing" | "watching" | "done";

export type LegAccountLevels = {
  entry: number | null;
  sl_levels: LegLevel[];
  target_levels: LegLevel[];
  primary_sl: number | null;
  trail_ref: number | null;
  hit_sl: number | null;
  hit_target: number | null;
  exit_reason: LegExitReason | null;
};

export type LegAccountStatus = "entering" | "open" | "exiting" | "closed" | "failed" | "exit_failed";

export type LegBrokerMismatch = {
  instrument: string;
  symbol: string;
  legs_net: number;
  broker_net: number;
  broker_avg: number | null;
  since_ms: number;
};

export type LegAccount = {
  account_id: number;
  broker_mismatch?: LegBrokerMismatch | null;
  multiplier: number;
  leverage?: string | null;
  lots: number;
  status: LegAccountStatus;
  entered: number;
  entry_avg: number | null;
  exited: number;
  exit_avg: number | null;
  pnl: number | null;
  error: string | null;
  stop_state?: LegStopState;
  stopped?: boolean;
  levels?: LegAccountLevels | null;
  exit_reason?: LegExitReason | null;
  orders: LegOrder[];
  label: string;
  broker: string | null;
  open_pnl: number | null;
  fill_pnl?: number | null;
  entry_at?: string | null;
  exit_at?: string | null;
};

export type LegOut = {
  uid: string;
  no_price_since_ms?: number | null;
  strategy_id: string;
  run_id: string;
  strategy_name: string;
  leg_id: string;
  cycle: number;
  name: string;
  instrument: string;
  symbol: string;
  display: string;
  underlying: string | null;
  segment: string;
  option_type: string | null;
  strike: number | null;
  expiry: string | null;
  expiry_at?: string | null;
  side: "buy" | "sell";
  lots: number;
  lot_size: number;
  qty: number;
  tick_size: number;
  currency: "INR" | "USD";
  state: LegState;
  position: boolean;
  phase: LegPhase;
  final: boolean;
  attention: boolean;
  mode: StrategyMode;
  check: "tick" | "close";
  sl: LegSl;
  target: LegTarget;
  trail: LegTrail;
  wait: LegWait;
  reentry_sl: LegReentry;
  reentry_tg: LegReentry;
  squareoff: string | string[];
  auto_rollover: boolean;
  remark: string | null;
  tag: string | null;
  execution: {
    mode: StrategyMode;
    product: string;
    accounts: { account_id: number; multiplier: number; leverage?: string }[];
    entry_order: LegOrderStyle;
    exit_order: LegOrderStyle;
    sl_order?: StopOrderSettings;
    levels_from?: LevelsFrom;
    hedge_first?: boolean;
  };
  entry_price: number | null;
  entry_spot: number | null;
  levels_base?: number | null;
  entry_at: string | null;
  sl_levels: LegLevel[];
  target_levels: LegLevel[];
  primary_sl: number | null;
  trail_ref: number | null;
  wait_trigger: { direction: "up" | "down"; value: number } | null;
  hit_sl: number | null;
  hit_target: number | null;
  exit_price: number | null;
  exit_at: string | null;
  exit_reason: LegExitReason | null;
  exit_remark: string | null;
  booked_pnl: number;
  open_lots: number;
  reentry_frozen: boolean;
  wait_frozen: boolean;
  expiry_exit_at_ms: number | null;
  session_exit_at_ms: number | null;
  stop_until_ms?: number | null;
  ltp: number | null;
  ltp_at_ms: number | null;
  created_at: string;
  updated_at: string;
  archived: boolean;
  version: number;
  mark: number | null;
  mark_at_ms: number | null;
  mark_live?: boolean;
  trail_on?: boolean;
  reentry_on?: boolean;
  open_pnl: number | null;
  pnl: number | null;
  fill_pnl?: number | null;
  accounts: LegAccount[];
  strategy_state: string | null;
  ended?: boolean;
  can_reenter?: boolean;
  reenter_blocked?: string | null;
};

export type Summary = {
  open: number;
  waiting: number;
  attention: number;
  open_pnl: number | null;
  booked_pnl: number;
  usd: { open_pnl: number | null; booked_pnl: number } | null;
};

export type LegList = { legs: LegOut[]; summary: Summary };

export type LegRowAccount = Pick<
  LegAccount,
  | "account_id"
  | "label"
  | "broker"
  | "multiplier"
  | "lots"
  | "status"
  | "entered"
  | "exited"
  | "entry_avg"
  | "exit_avg"
  | "open_pnl"
  | "pnl"
  | "fill_pnl"
  | "entry_at"
  | "exit_at"
  | "error"
  | "stop_state"
  | "broker_mismatch"
>;

export type LegRow = Pick<
  LegOut,
  | "uid"
  | "strategy_id"
  | "strategy_name"
  | "leg_id"
  | "name"
  | "display"
  | "symbol"
  | "instrument"
  | "segment"
  | "side"
  | "lots"
  | "lot_size"
  | "qty"
  | "open_lots"
  | "state"
  | "phase"
  | "final"
  | "attention"
  | "mode"
  | "currency"
  | "cycle"
  | "entry_price"
  | "entry_at"
  | "exit_price"
  | "exit_at"
  | "exit_reason"
  | "sl_levels"
  | "target_levels"
  | "primary_sl"
  | "hit_sl"
  | "hit_target"
  | "wait_trigger"
  | "reentry_frozen"
  | "can_reenter"
  | "reenter_blocked"
  | "strategy_state"
  | "mark"
  | "mark_at_ms"
  | "mark_live"
  | "no_price_since_ms"
  | "trail_on"
  | "reentry_on"
  | "open_pnl"
  | "pnl"
  | "fill_pnl"
  | "booked_pnl"
  | "updated_at"
  | "version"
> & { accounts: LegRowAccount[] };

export type LegEvent = { kind: string; message: string; at: string };

export type LegDetail = LegOut & { events: LegEvent[]; orders: Order[] };

export type LegStatusFilter = "open" | "closed" | "all";

export type LegRisk = { sl?: LegSl; target?: LegTarget; trail?: LegTrail };

export type LegAccountAction = "exit" | "retry" | "flat" | "stop";

function legPath(uid: string, action?: string): string {
  return `/legs/${encodeURIComponent(uid)}${action ? `/${action}` : ""}`;
}

export function strategyPath(id: number | string, action?: string): string {
  return `/strategies/${encodeURIComponent(String(id))}${action ? `/${action}` : ""}`;
}

export function legsPath(filter: {
  strategy_id?: number | string;
  status?: LegStatusFilter;
  date?: string;
  limit?: number;
}): string {
  const query = new URLSearchParams();
  if (filter.strategy_id !== undefined) query.set("strategy_id", String(filter.strategy_id));
  if (filter.status) query.set("status", filter.status);
  if (filter.date) query.set("date", filter.date);
  if (filter.limit) query.set("limit", String(filter.limit));
  const text = query.toString();
  return text ? `/legs?${text}` : "/legs";
}

export function strategyLogsPath(
  id: number | string,
  options: { after_id?: number | null; limit?: number } = {},
): string {
  const query = new URLSearchParams();
  if (options.after_id !== undefined && options.after_id !== null) query.set("after_id", String(options.after_id));
  if (options.limit) query.set("limit", String(options.limit));
  const text = query.toString();
  return `${strategyPath(id, "logs")}${text ? `?${text}` : ""}`;
}

export const strategiesApi = {
  list: () => api<StrategyOut[]>("/strategies"),
  create: (body: StrategyIn) => api<StrategyOut>("/strategies", { body }),
  check: (body: { code: string; class_name?: string | null }) => api<StrategyCodeCheck>("/strategies/check", { body }),
  services: () => api<StrategyServices>("/strategies/services"),
  get: (id: number | string) => api<StrategyDetail>(strategyPath(id)),
  update: (id: number | string, body: Partial<StrategyIn>) =>
    api<StrategyDetail>(strategyPath(id), { method: "PUT", body }),
  remove: (id: number | string) => api<void>(strategyPath(id), { method: "DELETE" }),
  start: (id: number | string, fresh = false) => api<StrategyOut>(strategyPath(id, "start"), { body: { fresh } }),
  stop: (id: number | string, squareoff = false) => api<StrategyOut>(strategyPath(id, "stop"), { body: { squareoff } }),
  restart: (id: number | string, fresh = false) => api<StrategyOut>(strategyPath(id, "restart"), { body: { fresh } }),
  squareoff: (id: number | string) => api<{ legs: LegOut[] }>(strategyPath(id, "squareoff"), { method: "POST" }),
  runs: (id: number | string) => api<RunOut[]>(strategyPath(id, "runs")),
  logs: (id: number | string, options: { after_id?: number | null; limit?: number } = {}) =>
    api<StrategyLogs>(strategyLogsPath(id, options)),
};

export const legsApi = {
  list: (filter: Parameters<typeof legsPath>[0]) => api<LegList>(legsPath(filter)),
  get: (uid: string) => api<LegDetail>(legPath(uid)),
  exit: (uid: string, remark?: string) => api<LegOut>(legPath(uid, "exit"), { body: remark ? { remark } : {} }),
  partialExit: (uid: string, lots: number) => api<LegOut>(legPath(uid, "partial-exit"), { body: { lots } }),
  modify: (uid: string, body: { what: "SL" | "target"; value: number; index?: number; force?: boolean }) =>
    api<LegOut>(legPath(uid, "modify"), { body }),
  risk: (uid: string, body: LegRisk) => api<LegOut>(legPath(uid, "risk"), { body }),
  reenter: (uid: string) => api<LegOut>(legPath(uid, "reenter"), { method: "POST" }),
  stopReentry: (uid: string) => api<LegOut>(legPath(uid, "stop-reentry"), { method: "POST" }),
  account: (uid: string, accountId: number, action: LegAccountAction, body?: { price?: number }) =>
    api<LegOut>(legPath(uid, `accounts/${accountId}/${action}`), body ? { body } : { method: "POST" }),
};

export type AlwaysOnPreview = {
  instruments: { key: string; symbol: string; account_id: number | null }[];
  warnings: string[];
};

export type HistoryKind = "spot" | "equity" | "future" | "option";

export type HistoryAccountRun = {
  id: number;
  broker: string;
  label: string;
  requests: number;
  rows: number;
  items: number;
  disabled: string | null;
};

export type HistoryRun = {
  run: string;
  reason: string | null;
  state: "done" | "stopped" | "failed" | string;
  started_at: string | null;
  finished_at: string | null;
  items: number;
  done: number;
  failed: number;
  skipped: number;
  rows: number;
  requests: number;
  accounts: HistoryAccountRun[];
  errors: { key: string; symbol: string; message: string }[];
  message: string | null;
};

export type HistoryServiceStatus = {
  ok: boolean;
  state: "idle" | "planning" | "downloading" | "stopping" | string;
  run: string | null;
  reason: string | null;
  started_at: string | null;
  items: number;
  done: number;
  failed: number;
  rows: number;
  requests: number;
  current: string[];
  accounts: HistoryAccountRun[];
  queued: boolean;
  last: HistoryRun | null;
  retry_at: string | null;
  message: string | null;
  greeks?: HistoryGreeksStep;
  backfill?: BackfillService;
};

export type HistoryGreeksStep = {
  state: "idle" | "calculating" | string;
  available: boolean | null;
  unit: {
    id: string;
    segment: string;
    name: string;
    start: string;
    end: string;
  } | null;
  done: number;
  rows: number;
  pending: number;
  failed: number;
  last_error: string | null;
};

export type HistoryKindCoverage = {
  kind: HistoryKind;
  wanted: number;
  stored: number;
  rows: number;
  first: string | null;
  last: string | null;
};

export type HistoryDailyCoverage = Omit<HistoryKindCoverage, "kind">;

export type HistorySource = {
  account_id: number;
  label: string;
  broker: string;
  logged_in: boolean;
  oi: boolean;
  max_days: number;
  verified: boolean;
};

export type HistoryStatus = {
  reachable: boolean;
  service: HistoryServiceStatus | null;
  enabled: boolean;
  store: {
    instruments: number;
    rows: number;
    size_bytes: number;
    kinds: HistoryKindCoverage[];
    unwanted: number;
    daily?: HistoryDailyCoverage;
    greeks?: {
      rows: number;
      days: number;
      pending: number;
      straddles?: number;
    };
  };
  through: Record<string, string | null>;
  waiting?: Record<string, number>;
  last_run: HistoryRun | null;
  backfills?: BackfillRun[];
  sources: HistorySource[];
  brokers?: string[];
  always_on: { key: string; symbol: string }[];
};

export type HistoryInstrument = {
  key: string;
  symbol: string;
  name: string | null;
  kind: HistoryKind;
  instrument_type: string | null;
  expiry: string | null;
  strike: string | number | null;
  wanted: boolean;
  start_day: string | null;
  end_day: string | null;
  rows: number | null;
  first: number | null;
  last: number | null;
  source: string | null;
  daily?: { start_day: string | null; end_day: string | null; rows: number } | null;
};

export type HistoryInstruments = {
  total: number;
  instruments: HistoryInstrument[];
};

export type Candle = {
  minute: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  oi: number | null;
  source: string | null;
  live?: boolean;
  backfilled?: boolean;
  greeks?: HistoryGreeks | null;
};

export type HistoryGreeks = Omit<LiveGreeks, "key" | "minute">;

export type Candles = {
  key: string;
  candles: Candle[];
  history_through: string | null;
};

export type ContinuousContract = {
  expiry: string;
  key: string | null;
  symbol: string;
  archived: boolean;
  start_day: string | null;
  end_day: string | null;
  rows: number | null;
};

export type ContinuousSeries = {
  segment: string;
  underlying: string;
  since: string | null;
  contracts: ContinuousContract[];
};

export type ContinuousCandle = Candle & {
  expiry: string | null;
  key: string | null;
};

export type ContinuousCandles = {
  underlying: string;
  segment: string;
  rank: number;
  symbol: string;
  since: string | null;
  candles: ContinuousCandle[];
};

export const historyApi = {
  status: () => api<HistoryStatus>("/history/status"),
  control: (action: "run" | "stop") =>
    api<{ reachable: boolean; service: HistoryServiceStatus }>("/history/control", { body: { action } }),
  deleteUnwanted: () =>
    api<{ instruments: number; rows: number }>("/history/instruments?scope=unwanted", { method: "DELETE" }),
};

export function historyInstrumentsPath(filter: {
  q?: string;
  kind?: string;
  wanted?: string;
  limit: number;
  offset: number;
}): string {
  const params = new URLSearchParams({
    limit: String(filter.limit),
    offset: String(filter.offset),
  });
  if (filter.q) params.set("q", filter.q);
  if (filter.kind) params.set("kind", filter.kind);
  if (filter.wanted) params.set("wanted", filter.wanted);
  return `/history/instruments?${params.toString()}`;
}

export function candlesPath(key: string, limit: number): string {
  return `/candles?${new URLSearchParams({ key, limit: String(limit) }).toString()}`;
}

export function continuousCandlesPath(
  series: { underlying: string; segment: string },
  rank: number,
  limit: number,
): string {
  const params = new URLSearchParams({
    underlying: series.underlying,
    segment: series.segment,
    rank: String(rank),
    limit: String(limit),
  });
  return `/candles/continuous?${params.toString()}`;
}

export type VolrixAccount = {
  id: number;
  sub: string;
  email: string;
  name: string;
  connected_at: string;
  last_used_at: string | null;
  needs_reconnect: boolean;
  last_error: string | null;
  chat: VolrixChat;
};

export type VolrixChatMode = "off" | "read" | "act";

export type VolrixChatStatus = "off" | "connecting" | "setup" | "ready" | "offline" | "reconnect" | "stopped";

export type VolrixChat = {
  mode: VolrixChatMode;
  status: VolrixChatStatus;
  detail: string | null;
  setup_url: string | null;
};

export type VolrixChatAction = {
  id: number;
  at: string;
  account_id: number | null;
  email: string;
  mode: string;
  method: string;
  tool: string;
  summary: string;
  outcome: "ok" | "error" | "refused" | "invalid" | "too_large" | "timeout" | "cancelled" | "busy";
  detail: string;
  duration_ms: number;
};

export type VolrixChatActions = {
  items: VolrixChatAction[];
  total: number;
  limit: number;
  offset: number;
  other_calls: Record<string, number>;
};

export type VolrixImported = {
  strategy_id: number;
  name: string;
  revision: number;
};

export type VolrixStrategy = {
  id: string;
  title: string;
  description?: string | null;
  market?: string | null;
  symbol?: string | null;
  strategy_api?: string | null;
  folder?: { id: string; name: string } | null;
  revision?: number;
  updated_at?: string | null;
  imported: VolrixImported | null;
};

export type VolrixStrategies = {
  items: VolrixStrategy[];
  total: number;
  limit: number;
  offset: number;
};

export type StrategyDraft = {
  title: string;
  name: string;
  description: string;
  code: string | null;
  market: string | null;
  market_name: string | null;
  symbol: string | null;
  timeframe: number | null;
  intraday: boolean | null;
  params: (Partial<StrategyIn["params"]> & { symbol: string }) | null;
  notes: string[];
  problem: string | null;
  source: { kind: "file" | "link" | "account"; label: string; account_id?: number; volrix_id?: string };
};

export type StrategyDrafts = { drafts: StrategyDraft[]; folder: string | null };

export const volrixApi = {
  accounts: () => api<VolrixAccount[]>("/volrix/accounts"),
  connect: (returnTo: string) =>
    api<{ url: string }>("/volrix/connect", {
      body: { origin: window.location.origin, return_to: returnTo },
    }),
  callback: (params: { state: string; code: string | null; error: string | null }) =>
    api<{ account: VolrixAccount; return_to: string }>("/volrix/callback", {
      body: params,
    }),
  disconnect: (id: number) => api<void>(`/volrix/accounts/${id}`, { method: "DELETE" }),
  setChat: (id: number, mode: VolrixChatMode) =>
    api<VolrixAccount>(`/volrix/accounts/${id}/chat`, { method: "PUT", body: { mode } }),
  chatActions: (limit = 50) => api<VolrixChatActions>(`/volrix/chat/actions?limit=${limit}`),
  strategies: (id: number, search = "", { limit = 50, offset = 0 }: { limit?: number; offset?: number } = {}) =>
    api<VolrixStrategies>(
      `/volrix/accounts/${id}/strategies?limit=${limit}&offset=${offset}${search ? `&search=${encodeURIComponent(search)}` : ""}`,
    ),
  draftFromFile: (text: string) => api<StrategyDrafts>("/volrix/drafts/file", { body: { text } }),
  draftFromLink: (url: string) => api<StrategyDrafts>("/volrix/drafts/link", { body: { url } }),
  draftFromAccount: (id: number, strategyId: string) =>
    api<StrategyDrafts>(`/volrix/accounts/${id}/strategies/${encodeURIComponent(strategyId)}/draft`),
  import: (id: number, strategyId: string) =>
    api<VolrixImported>(`/volrix/accounts/${id}/strategies/${encodeURIComponent(strategyId)}/import`, {
      method: "POST",
    }),
};

export type BookInstrument = {
  key: string;
  segment: string;
  exchange: string;
  token: string;
  symbol: string;
  display_name: string;
  name: string;
  instrument_type: string;
  expiry: string | null;
  strike: string | null;
  lot_size: number;
  tick_size: string | null;
};

export type BookBrokerInstrument = { exchange: string | null; token: string | null; symbol: string | null };

export type BookQuantityUnit = "shares" | "lots" | "broker";

export type BookOrderRow = {
  order_id: string;
  exchange_order_id: string | null;
  client_id: string | null;
  placed_by_volrix: boolean;
  intent_id?: string | null;
  instrument: BookInstrument | null;
  broker_instrument: BookBrokerInstrument;
  side: string | null;
  product: string | null;
  order_type: string | null;
  validity: string | null;
  after_market: boolean | null;
  currency: string;
  quantity_unit: BookQuantityUnit;
  quantity: number;
  filled_qty: number;
  pending_qty: number;
  cancelled_qty: number;
  price: string | null;
  trigger_price: string | null;
  average_price: string | null;
  status: "PENDING" | "EXECUTED" | "CANCELLED" | "REJECTED";
  broker_status: string | null;
  message: string | null;
  placed_at: string | null;
  exchange_at: string | null;
};

export type BookPositionRow = {
  currency: string;
  inr: { rate: string; pnl: string | null; last_price: string | null; net_avg: string | null } | null;
  instrument: BookInstrument | null;
  broker_instrument: BookBrokerInstrument;
  product: string | null;
  quantity_unit: BookQuantityUnit;
  net_qty: number;
  buy_qty: number | null;
  sell_qty: number | null;
  overnight_qty: number | null;
  buy_avg: string | null;
  sell_avg: string | null;
  net_avg: string | null;
  last_price: string | null;
  realised_pnl: string | null;
  unrealised_pnl: string | null;
  pnl: string | null;
};

export type BookState = "ok" | "logged_out" | "expired" | "error" | "unsupported";

type BookEnvelope = {
  account_id: number;
  label: string;
  broker: string;
  broker_name: string;
  state: BookState;
  error: string | null;
  failure?: Failure | null;
  said?: string | null;
  fetched_at: string | null;
  age_ms: number | null;
};

export type AccountOrderBook = BookEnvelope & { orders: BookOrderRow[] };

export type AccountPositions = BookEnvelope & { positions: BookPositionRow[] };

export type ReconcileStatus =
  | "legs"
  | "missing"
  | "not_ours"
  | "qty"
  | "order"
  | "avg"
  | "pnl"
  | "unit"
  | "history"
  | "carried"
  | "match";

export type ReconcileHolding = "match" | "differs" | "broker_only" | "volrix_only";

export type ReconcileLegHolding = {
  uid: string;
  strategy_id: string;
  strategy_name: string | null;
  leg: string;
  symbol: string | null;
  product: string | null;
  side: "buy" | "sell" | string;
  lots: number;
  entry_avg: string | null;
};

export type ReconcileSides = {
  net_qty: number;
  buy_qty: number;
  sell_qty: number;
  buy_avg: string | null;
  sell_avg: string | null;
};

export type ReconcileOurOrder = {
  intent_id: string;
  client_id: string;
  seq: number;
  strategy_id: string | null;
  strategy_name: string | null;
  leg_uid: string | null;
  leg: string | null;
  source: string | null;
  side: string;
  order_type: string | null;
  quantity: number;
  filled_qty: number;
  price: string | null;
  average_price: string | null;
  status: string;
  broker_status: string | null;
  broker_order_id: string | null;
  exchange_order_id: string | null;
  placed_at: string | null;
  exchange_at: string | null;
};

export type ReconcileBrokerOrder = {
  order_id: string;
  exchange_order_id: string | null;
  client_id: string | null;
  placed_by_volrix: boolean;
  side: string | null;
  order_type: string | null;
  quantity: number;
  filled_qty: number;
  price: string | null;
  average_price: string | null;
  status: string;
  broker_status: string | null;
  message: string | null;
  placed_at: string | null;
  exchange_at: string | null;
};

export type ReconcilePair = {
  kind: "match" | "differs" | "missing" | "beyond_book" | "not_sent" | "not_ours" | "tagged";
  problems: string[];
  ours: ReconcileOurOrder | null;
  broker: ReconcileBrokerOrder | null;
};

export type ReconcileLine = {
  key: string;
  instrument_key: string | null;
  name: string;
  product: string | null;
  currency: string;
  quantity_unit: BookQuantityUnit;
  tick_size: string;
  status: ReconcileStatus;
  checks: { kind: string; text: string }[];
  broker: {
    net_qty: number;
    buy_qty: number | null;
    sell_qty: number | null;
    buy_avg: string | null;
    sell_avg: string | null;
    net_avg: string | null;
    overnight_qty: number | null;
    last_price: string | null;
    realised_pnl: string | null;
    unrealised_pnl: string | null;
  } | null;
  broker_today: ReconcileSides;
  carried_qty: number | null;
  carried_source: "broker" | "order_book" | null;
  ours: ReconcileSides & { realised_pnl: string | null };
  legs_qty: number | null;
  legs: ReconcileLegHolding[];
  holding: ReconcileHolding | null;
  realised_note: string | null;
  orders: ReconcilePair[];
};

export type AccountReconcile = {
  account_id: number;
  label: string;
  broker: string;
  broker_name: string;
  state: BookState;
  error: string | null;
  fetched_at: string | null;
  day: string;
  positions_compared: boolean;
  history_from: string | null;
  history_covers_day: boolean;
  problems: number;
  counts: Partial<Record<ReconcileStatus, number>>;
  lines: ReconcileLine[];
};

export type Currency = "INR" | "USD";
type Amounts = { open: number; booked: number; total: number; stale: boolean };
/** P&L from entry. `day` is the part of it made today, which differs for positions held since an earlier day. */
export type Money = Amounts & { day?: Amounts };
export type MoneyByCurrency = Partial<Record<Currency, Money>>;
export type MarketGroup = "indices" | "stocks" | "mcx" | "delta";

export type MonitorIssue = {
  severity: "critical" | "warning" | "info";
  kind: "logged_out" | "strategy_down" | "leg_attention" | "account_error" | "stream" | "paused" | string;
  title: string;
  detail: string;
  strategy_id?: number;
  account_id?: number;
};

export type MonitorStrategyAccount = {
  account_id: number;
  label: string;
  broker: string | null;
  linked: boolean;
  enabled: boolean;
  multiplier: number | null;
  logged_in: boolean;
  open_lots: number;
  open_legs?: number;
  money: MoneyByCurrency;
  errors: string[];
};

export type MonitorStrategy = {
  id: number;
  name: string;
  mode: "live" | "paper";
  kind?: StrategyKind;
  state: StrategyState;
  state_message: string | null;
  desired_state: "running" | "stopped";
  running: boolean;
  entries_paused: boolean;
  autorun?: boolean;
  symbol: string;
  market: MarketGroup;
  currency: Currency;
  last_candle: string | null;
  open_legs: number;
  waiting_legs: number;
  attention: number;
  money: MoneyByCurrency;
  accounts: MonitorStrategyAccount[];
};

export type MonitorAccount = {
  account_id: number;
  label: string;
  broker: string | null;
  broker_name: string;
  mode: "live" | "paper";
  logged_in: boolean;
  disabled?: boolean;
  /** What stopped the account, such as "max loss" or "moved stop". */
  limit_hit?: string | null;
  money: MoneyByCurrency;
  open_legs: number;
  running_strategies: number;
  strategies: {
    strategy_id: number;
    name: string;
    mode?: "live" | "paper";
    running?: boolean;
    multiplier: number | null;
    open_legs?: number;
    open_lots: number;
    money: MoneyByCurrency;
  }[];
};

export type MonitorStream = {
  state: string;
  running: boolean;
  market_open: boolean;
  ticks_per_s: number | null;
  message: string | null;
  connections: {
    label: string;
    broker: string;
    state: string;
    instruments: number;
    last_tick_age: number | null;
    error: string | null;
  }[];
} | null;

export type MonitorSummary = {
  at: string;
  server_time_ms: number;
  today: string;
  totals: { live: MoneyByCurrency; paper: MoneyByCurrency };
  accounts: MonitorAccount[];
  strategies: MonitorStrategy[];
  legs?: LegRow[];
  issues: MonitorIssue[];
  stream: MonitorStream;
};

export type StrategyLink = {
  account_id: number;
  label: string;
  broker: string;
  broker_name: string;
  multiplier: number;
  leverage: string | null;
  enabled: boolean;
  logged_in: boolean;
  open_lots: number;
};

export type StrategyControls = {
  strategy_id: number;
  mode: "live" | "paper";
  kind: StrategyKind;
  running: boolean;
  entries_paused: boolean;
  delta: boolean;
  accounts: StrategyLink[];
  note: string;
};

export type ExitResult = {
  requested: number;
  sent: number;
  failed: { uid: string; account_id: number; error: string }[];
};

export type ApiTokenScope = "read" | "full";
export type ApiTokenRow = {
  id: number;
  name: string;
  prefix: string;
  scope: ApiTokenScope;
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
  expired: boolean;
};
export type NewApiToken = ApiTokenRow & { token: string };

export type OAuthRequest = {
  client_name: string;
  redirect_host: string;
  requested_scope: ApiTokenScope | null;
  deny: string;
  problem: string | null;
};

export type SystemFigure = { label: string; value: number | string | null; unit: "bytes" | null };

export type SystemServiceState = "up" | "starting" | "down";

export type SystemService = {
  name: string;
  state: SystemServiceState;
  started_at: string | null;
  uptime_s: number | null;
  cpu_percent: number | null;
  rss_bytes: number | null;
  threads: number | null;
  processes: number | null;
  restarts: number | null;
  measured: boolean;
  python: string | null;
  figures: SystemFigure[];
  note: string | null;
};

export type SystemMachine = {
  kind: "docker-vm" | "host" | "machine";
  label: string;
  kernel: string;
  cpus: number;
  cpu_percent: number | null;
  load: number[] | null;
  memory: { total: number; used: number; available: number };
  disk: { path: string; total: number; used: number; free: number } | null;
  uptime_s: number;
  limits: { memory_bytes: number | null; cpus: number | null };
};

export type SystemFiles = {
  path: string;
  sqlite: number | null;
  backups: number | null;
  backup_count: number;
  history: number | null;
  instruments: number | null;
  other: number | null;
};

export type SystemJetStream = {
  bytes: number;
  messages: number;
  max_bytes: number | null;
  streams: { name: string; messages: number; bytes: number; consumers: number }[];
};

export type SystemStatus = {
  at: string;
  machine: SystemMachine | null;
  services: SystemService[];
  storage: {
    files: SystemFiles | null;
    redis: { used_bytes: number; peak_bytes: number; max_bytes: number | null; keys: number } | null;
    jetstream: SystemJetStream | null;
  };
  versions: {
    commit: string | null;
    branch: string | null;
    python: string;
    nats: string | null;
    redis: string | null;
  };
  problems: string[];
};

export type FrontendProcess = {
  pid: number;
  started_at: string;
  uptime_s: number;
  rss_bytes: number;
  cpu_percent: number | null;
  node: string;
  mode: string;
};

export type PerformanceMode = "live" | "paper";
export type PerformanceBasis = "net" | "gross";
export type BrokerageMethod = "order" | "lot" | "percent";

export type PerformanceBuild = {
  built: number;
  updated: number;
  unchanged: number;
  skipped: number;
  mismatches: number;
  broker_checked: number;
  skipped_legs: { leg_uid: string; account_id: number; reason: string }[];
};

export type PerformanceLastBuild = PerformanceBuild & { at: string };

export type PerformanceScopes = {
  strategies: {
    id: number;
    name: string;
    trades: number;
    modes: PerformanceMode[];
    currencies: string[];
    accounts: number[];
  }[];
  accounts: {
    id: number;
    label: string;
    broker: string | null;
    trades: number;
    modes: PerformanceMode[];
    currencies: string[];
  }[];
  last_build: PerformanceLastBuild | null;
  pending: number;
};

export type PerformanceDrawdownPeriod = {
  startDate: string;
  endDate: string;
  drawdownDays: number;
  tradingDays: number;
  totalTrades: number;
  maxDrawdown: number;
  maxDrawdownDate: string;
  timeForMaxDrawdown: number;
  timeForRecovery: number | null;
  recovered: boolean;
};

export type PerformanceMetrics = Partial<{
  period: string;
  totalTrades: number;
  avgTradesPerDay: number;
  totalReturns: number | null;
  slippage_cost: number | null;
  maxDrawdown: number | null;
  maxdrawdown_Date: string | null;
  returntoMaxDD: number | null;
  "avgProfit/trade": number | null;
  "avgLoss/trade": number | null;
  "winRate(trades)": number | null;
  "winRate(daily)": number | null;
  consecutiveWinsNo: number | null;
  consecutiveWinsPnl: number | null;
  consecutiveLossNo: number | null;
  consecutiveLossPnl: number | null;
  rrRatio: number | null;
  expectancy: number | null;
  profitFactor: number | null;
  avgMonthly: number | null;
  capital: number | null;
  returnOnCapitalPct: number | null;
  annualReturnOnCapitalPct: number | null;
  maxDrawdownPct: number | null;
  annualVolatilityPct: number | null;
  sharpeRatio: number | null;
  sortinoRatio: number | null;
  calmarRatio: number | null;
  cagrPct: number | null;
  transaction_cost: number | null;
  brokerage_cost: number | null;
  brokerage_gst_cost: number | null;
  recoveryFactor: number | null;
  drawdownPeriods: PerformanceDrawdownPeriod[];
  highestDrawdownPeriod: PerformanceDrawdownPeriod | null;
  pnlCurrency: string;
}>;

export type PerformanceDay = { date: string; pnl: number };

export type PerformanceReport = {
  scope: { strategy_id: number | null; account_id: number | null; start: string | null; end: string | null };
  mode: PerformanceMode;
  modes: PerformanceMode[];
  currency: string;
  currencies: string[];
  usd_inr: number | null;
  basis: PerformanceBasis;
  capital: number | null;
  capital_saved: number | null;
  trades: number;
  last_build: PerformanceLastBuild | null;
  metrics: PerformanceMetrics;
  daywisePnl: { date: string; pnl: number; cumulativePnl: number }[];
  tradewisePnl: {
    index: number;
    symbol: string | null;
    tag: string | null;
    exitTime: string | null;
    exitDate: string | null;
    pnl: number;
    cumulativePnl: number;
  }[];
  drawdown: {
    series: { date: string; cumulativePnl: number; peak: number; drawdown: number }[];
    drawdownPeriods: PerformanceDrawdownPeriod[];
  };
  days: Partial<{
    bestDay: PerformanceDay;
    worstDay: PerformanceDay;
    avgProfitableDay: number | null;
    avgLosingDay: number | null;
    profitableDays: number;
    losingDays: number;
    activeDays: number;
  }>;
  charges: {
    gross: number | null;
    charges: number | null;
    net: number | null;
    transactionCost: number | null;
    brokerage: number | null;
    orders: number;
    chargesPctOfGross: number | null;
    estimated: boolean;
    actualCharges: number | null;
    actualNet: number | null;
    excluded: PerformanceChargeKey[];
    excludedAmount: number | null;
    breakdown: Record<PerformanceChargeKey, number | null>;
  };
  recon: Partial<Record<"matched" | "checked" | "mismatch" | "manual", number>>;
  contributions: Partial<Record<PerformanceGroup, PerformanceContribution[]>>;
  monthly: { year: number; month: number; pnl: number; returnPct: number | null; days: number }[];
  yearly: {
    year: number;
    pnl: number;
    returnPct: number | null;
    maxDrawdown: number;
    maxDrawdownPct: number | null;
    winDays: number;
    lossDays: number;
    winRate: number | null;
  }[];
  weekday: { weekday: string; pnl: number; days: number; winDays: number; avg: number }[];
};

export type PerformanceReconCheck = { kind: string; ok: boolean; text: string };

export type PerformanceTrade = {
  id: number;
  leg_uid: string;
  account_id: number;
  account: string | null;
  strategy_id: number;
  strategy_name: string;
  leg_name: string | null;
  cycle: number;
  mode: PerformanceMode;
  broker: string | null;
  instrument: string;
  exchange: string;
  display: string | null;
  segment: string | null;
  product: string | null;
  currency: string;
  side: "buy" | "sell";
  lots: number;
  qty: number;
  entry_at: string;
  exit_at: string;
  entry_date: string;
  exit_date: string;
  entry_price: number;
  exit_price: number;
  entry_reference: number | null;
  exit_reference: number | null;
  gross_pnl: number;
  transaction_cost: number;
  brokerage: number;
  net_pnl: number;
  charges: Record<string, unknown>;
  orders: number;
  exit_reason: string | null;
  exit_remark: string | null;
  recon_status: "matched" | "checked" | "mismatch" | "manual";
  native_currency: string;
  usd_inr: number | null;
  recon: {
    checks?: PerformanceReconCheck[];
    broker?: { state: "match" | "mismatch" | "unavailable" | "pending"; text?: string; problems?: string[] };
  };
};

export type PerformanceBrokerage = {
  account_id: number;
  label: string;
  broker: string | null;
  method: BrokerageMethod;
  rate: number;
  percent: number;
};

export type PerformanceGroup = "account" | "strategy" | "pair";

export type PerformanceContribution = {
  key: string;
  account_id: number | null;
  account: string | null;
  strategy_id: number | null;
  strategy: string | null;
  trades: number;
  pnl: number | null;
  gross: number | null;
  charges: number | null;
  share: number | null;
  winRate: number | null;
  profitFactor: number | null;
  maxDrawdown: number | null;
  lastExit: string;
};

export type PerformanceChargeKey =
  | "stt"
  | "stamp"
  | "exchange"
  | "sebi"
  | "gst"
  | "tradingFee"
  | "brokerageFee"
  | "brokerageGst";

export type PerformanceFilter = {
  strategy_id?: number | null;
  account_id?: number | null;
  mode?: PerformanceMode | null;
  currency?: string | null;
  basis?: PerformanceBasis;
  start?: string | null;
  end?: string | null;
  exclude?: PerformanceChargeKey[];
};

export function performancePath(kind: "report" | "trades", filter: PerformanceFilter): string {
  const query = new URLSearchParams();
  if (filter.strategy_id) query.set("strategy_id", String(filter.strategy_id));
  if (filter.account_id) query.set("account_id", String(filter.account_id));
  if (filter.mode) query.set("mode", filter.mode);
  if (filter.currency) query.set("currency", filter.currency);
  if (kind === "report" && filter.basis) query.set("basis", filter.basis);
  if (kind === "report" && filter.exclude?.length) query.set("exclude", filter.exclude.join(","));
  if (filter.start) query.set("start", filter.start);
  if (filter.end) query.set("end", filter.end);
  const text = query.toString();
  return `/performance/${kind}${text ? `?${text}` : ""}`;
}

export const performanceApi = {
  scopes: () => api<PerformanceScopes>("/performance/scopes"),
  report: (filter: PerformanceFilter) => api<PerformanceReport>(performancePath("report", filter)),
  trades: (filter: PerformanceFilter) => api<PerformanceTrade[]>(performancePath("trades", filter)),
  build: (rebuild = false) => api<PerformanceBuild>("/performance/build", { body: { rebuild } }),
  saveCapital: (body: {
    strategy_id: number | null;
    account_id: number | null;
    mode: PerformanceMode;
    currency: string;
    capital: number | null;
  }) => api<{ capital: number | null }>("/performance/capital", { method: "PUT", body }),
  brokerage: () => api<PerformanceBrokerage[]>("/performance/brokerage"),
  saveBrokerage: (accountId: number, body: { method: BrokerageMethod; rate: number; percent: number }) =>
    api<PerformanceBrokerage & { repriced: number }>(`/performance/brokerage/${accountId}`, { method: "PUT", body }),
};

export type UnattendedManual = {
  trade_id: number;
  exit_price: number;
  exit_at: string;
  note: string | null;
  at: string;
  gross_pnl: number;
  net_pnl: number;
};

export type UnattendedItem = {
  leg_uid: string;
  account_id: number;
  account: string;
  strategy_id: number;
  strategy_name: string;
  leg_name: string | null;
  display: string | null;
  instrument: string;
  side: "buy" | "sell";
  product: string | null;
  currency: string;
  trade_date: string;
  phase: string | null;
  status: string | null;
  entered: number;
  exited: number;
  open_lots: number;
  lot_size: number;
  open_qty: number;
  entry_avg: number | null;
  exit_avg: number | null;
  entry_at: string | null;
  last_price: number | null;
  suggested_exit_at: string;
  reason: string;
  manual: UnattendedManual | null;
};

export const unattendedApi = {
  list: () => api<UnattendedItem[]>("/performance/unattended"),
  close: (legUid: string, accountId: number, body: { exit_price: number; exit_at?: string; note?: string }) =>
    api<{ trade_id: number; gross_pnl: number; net_pnl: number; recon_status: string }>(
      `/performance/unattended/${encodeURIComponent(legUid)}/${accountId}`,
      { method: "PUT", body },
    ),
  remove: (legUid: string, accountId: number) =>
    api<void>(`/performance/unattended/${encodeURIComponent(legUid)}/${accountId}`, { method: "DELETE" }),
};

export type DomainSettings = {
  domain: string | null;
  url: string | null;
  linked_at: string | null;
  public_url: string;
  redirect_url: string;
};

export type DomainCheckPart = { ok: boolean | null; error: string | null };

export type DomainCheck = {
  domain: string | null;
  server_ip: string | null;
  caddy: DomainCheckPart;
  dns: (DomainCheckPart & { addresses: string[] }) | null;
  https: DomainCheckPart | null;
  ready: boolean;
  checked_at: string;
};
