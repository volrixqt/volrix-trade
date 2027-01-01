from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote


@dataclass(frozen=True)
class Route:
    name: str
    title: str
    description: str
    method: str
    path: str
    read_only: bool = False
    destructive: bool = False


@dataclass(frozen=True)
class Shape:
    schema: dict[str, Any]
    path_names: tuple[str, ...]
    query_names: tuple[str, ...]
    body_names: tuple[str, ...]
    whole_body: bool
    has_body: bool
    required: tuple[str, ...]


def R(name: str, title: str, description: str, method: str, path: str, **flags: bool) -> Route:
    return Route(name, title, description, method, path, **flags)


RO = {"read_only": True}
DANGER = {"destructive": True}

ROUTES: list[Route] = [
    R(
        "list_brokers",
        "Brokers",
        "Supported brokers: the credential fields each needs, its login style and segments.",
        "GET",
        "/api/brokers",
        **RO,
    ),
    R(
        "get_account",
        "Account details",
        "One broker account: broker, label, login state, static IP, automatic login, disabled flag.",
        "GET",
        "/api/accounts/{account_id}",
        **RO,
    ),
    R(
        "create_account",
        "Add a broker account",
        "Add a broker account. credentials holds the fields list_brokers names for that broker; they pass through "
        "this conversation, so offer the website for secrets. login_method picks one of the broker's login_methods; "
        "one with code_login is logged in from the account's page on the website, or by automatic login.",
        "POST",
        "/api/accounts",
    ),
    R(
        "update_account",
        "Change a broker account",
        "Change an account's label, static IP, automatic login and its time, or credentials. A change that would "
        "disturb a running strategy or open leg is refused with what uses it, unless force=true.",
        "PATCH",
        "/api/accounts/{account_id}",
        **DANGER,
    ),
    R(
        "delete_account",
        "Delete a broker account",
        "Delete a broker account; refused while anything uses it.",
        "DELETE",
        "/api/accounts/{account_id}",
        **DANGER,
    ),
    R(
        "disable_account",
        "Disable an account",
        "Stop every order on an account without deleting it. Refused while a strategy runs on it, a leg holds lots "
        "there or one of its orders is still working.",
        "POST",
        "/api/accounts/{account_id}/disable",
        **DANGER,
    ),
    R(
        "enable_account",
        "Enable an account",
        "Allow orders on a disabled account again.",
        "POST",
        "/api/accounts/{account_id}/enable",
        **DANGER,
    ),
    R(
        "start_broker_login",
        "Start a broker login",
        "Start a browser login: returns the broker's login URL for the user to open. After they log in, pass the "
        "address the broker sent them to into finish_broker_login.",
        "POST",
        "/api/accounts/{account_id}/login/manual",
    ),
    R(
        "finish_broker_login",
        "Finish a broker login",
        "Finish a browser login with the full address the broker redirected to after the user logged in.",
        "POST",
        "/api/accounts/{account_id}/login/paste",
    ),
    R(
        "auto_login",
        "Log in automatically",
        "Log an account in now with its saved credentials, where the broker allows it.",
        "POST",
        "/api/accounts/{account_id}/login/auto",
    ),
    R(
        "check_broker_session",
        "Check a broker session",
        "Ask the broker whether the account's session still works; a refused one is cleared.",
        "POST",
        "/api/accounts/{account_id}/session/check",
    ),
    R(
        "logout_broker",
        "Log out of a broker",
        "End an account's broker session here. Refused while a strategy uses the account unless force=true; its "
        "strategies can't place orders until it logs in again.",
        "POST",
        "/api/accounts/{account_id}/logout",
        **DANGER,
    ),
    R(
        "get_account_leverage",
        "Delta leverage",
        "A Delta Exchange account's leverage per perpetual: ours, Delta's current value and the limits.",
        "GET",
        "/api/accounts/{account_id}/leverage",
        **RO,
    ),
    R(
        "set_account_leverage",
        "Set Delta leverage",
        'Set leverage per perpetual on a Delta Exchange account, e.g. {"BTCUSD": "10"}; null clears ours. Applied on '
        "Delta at once, which re-margins open orders on that contract.",
        "PUT",
        "/api/accounts/{account_id}/leverage",
        **DANGER,
    ),
    R(
        "get_account_limits",
        "Account max loss and target",
        "BETA. An account's daily max loss and max target, the strategy P&L counted against them (pnl_today counts carried "
        "positions from the previous close, pnl_entry from entry; count_from says which one is used), and whether the "
        "account was stopped by one (hit, closing while exits are still going out, not_closed for positions whose exit failed: each "
        "exit is sent once, so the user has to close those). today_stop and today_target are "
        "P&L levels that replace the limits for today only.",
        "GET",
        "/api/accounts/{account_id}/limits",
        **RO,
    ),
    R(
        "set_account_limits",
        "Set account max loss and target",
        "BETA. Set an account's daily max loss and max target as positive amounts in INR, or for Delta in the currency get_account_limits shows (or the one in "
        "currency); send "
        "both, null for none. count_from sets how positions held since an earlier day count: today (only today's move, "
        "from the previous close) or entry (whole P&L since entry); leave it out to keep the saved choice. To move the "
        "stop or target during the day, set today_stop or today_target to the P&L it should act at: today_stop 5000 "
        "protects a profit of 5000, -3000 stops at a loss of 3000. They replace the limits for today only; null removes "
        "one, leaving it out keeps it. When a limit is hit, Volrix cancels the account's entries, exits every strategy "
        "position there at market and blocks new entries there for the day; strategies keep running on their other "
        "accounts. Each exit is sent once; if one fails, the user gets an alert and has to close that position. "
        "Refused if the P&L is already past it.",
        "PUT",
        "/api/accounts/{account_id}/limits",
        **DANGER,
    ),
    R(
        "resume_account_after_limit",
        "Resume an account stopped by its limit",
        "BETA. Let strategies enter on an account again the same day after its max loss or target stopped it. Refused while "
        "P&L is still past the limit (move or raise it first) or a position whose exit failed is still open. "
        "Keeps a position still waiting for its closed market to open.",
        "POST",
        "/api/accounts/{account_id}/limits/resume",
        **DANGER,
    ),
    R(
        "get_account_funds",
        "Account funds",
        "One account's available and used margin, read from the broker now.",
        "GET",
        "/api/accounts/{account_id}/funds",
        **RO,
    ),
    R(
        "preview_test_order",
        "Preview a test order",
        "What a one-share test order on an account would be: instrument, price and checks.",
        "GET",
        "/api/accounts/{account_id}/test-order/preview",
        **RO,
    ),
    R(
        "list_test_orders",
        "Test orders",
        "An account's test orders and their status.",
        "GET",
        "/api/accounts/{account_id}/test-orders",
        **RO,
    ),
    R(
        "place_test_order",
        "Place a test order",
        "Place a real one-share limit order on a live account to check the connection, normally priced away from "
        "the market so it rests.",
        "POST",
        "/api/accounts/{account_id}/test-orders",
        **DANGER,
    ),
    R(
        "refresh_test_order",
        "Refresh a test order",
        "Read a test order's status from the broker again.",
        "POST",
        "/api/test-orders/{order_id}/refresh",
    ),
    R(
        "cancel_test_order",
        "Cancel a test order",
        "Cancel a resting test order at the broker.",
        "POST",
        "/api/test-orders/{order_id}/cancel",
        **DANGER,
    ),
    R(
        "get_all_broker_positions",
        "Broker positions, all accounts",
        "Every account's net positions as the broker reports them.",
        "GET",
        "/api/positions",
        **RO,
    ),
    R(
        "get_broker_positions",
        "Broker positions",
        "One account's net positions as the broker reports them.",
        "GET",
        "/api/accounts/{account_id}/positions",
        **RO,
    ),
    R(
        "get_all_order_books",
        "Broker order books, all accounts",
        "Every account's order book as the broker reports it.",
        "GET",
        "/api/orderbook",
        **RO,
    ),
    R(
        "get_order_book",
        "Broker order book",
        "One account's order book as the broker reports it.",
        "GET",
        "/api/accounts/{account_id}/orderbook",
        **RO,
    ),
    R(
        "place_order",
        "Place a manual order",
        "Place an order on one account through the engine, outside any strategy. instrument is an instrument key "
        "(search_instruments). quantity for F&O, MCX and Delta is in LOTS, not units: 1 is one lot (one NIFTY lot "
        "is 65 units, so send 1, not 65); cash quantity is in shares. A lot quantity that is an exact multiple of "
        "the lot size is refused unless confirm_quantity is true; set it only when the user asked for that many "
        "lots. The same intent_id again returns the existing order.",
        "POST",
        "/api/orders",
        **DANGER,
    ),
    R(
        "list_orders",
        "Orders",
        "Orders Volrix sent on one IST day (default today), newest first, with fills.",
        "GET",
        "/api/orders",
        **RO,
    ),
    R(
        "get_order",
        "Order details",
        "One order with its broker children, trades and events.",
        "GET",
        "/api/orders/{intent_id}",
        **RO,
    ),
    R(
        "cancel_order",
        "Cancel an order",
        "Cancel every open part of an order.",
        "POST",
        "/api/orders/{intent_id}/cancel",
        **DANGER,
    ),
    R(
        "modify_order",
        "Modify an order",
        "Change the type, price or trigger of every open part of an order. Quantity can't change.",
        "POST",
        "/api/orders/{intent_id}/modify",
        **DANGER,
    ),
    R(
        "mark_order_not_placed",
        "Mark an order as not at the broker",
        "For an order the broker never confirmed (unconfirmed): mark its unconfirmed parts rejected, only after "
        "checking the broker's order book shows no such order. Refused for a final or confirmed order.",
        "POST",
        "/api/orders/{intent_id}/not-placed",
        **DANGER,
    ),
    R(
        "get_public_ip",
        "Server IP",
        "This server's public IP address, which brokers see for direct accounts.",
        "GET",
        "/api/network/public-ip",
        **RO,
    ),
    R(
        "list_static_ips",
        "Static IPs",
        "Static IP proxies and the accounts using each.",
        "GET",
        "/api/static-ips",
        **RO,
    ),
    R(
        "get_static_ip",
        "Static IP details",
        "One static IP proxy with its last check.",
        "GET",
        "/api/static-ips/{static_ip_id}",
        **RO,
    ),
    R(
        "create_static_ip",
        "Add a static IP",
        "Add a static IP proxy that accounts can route their broker calls through. It logs in with a user ID and "
        "password, or with an access token sent as a Proxy-Authorization: Bearer header (HTTP and HTTPS only).",
        "POST",
        "/api/static-ips",
    ),
    R(
        "update_static_ip",
        "Change a static IP",
        "Change a static IP proxy's label, type, host, port or login (user ID and password, or access token).",
        "PATCH",
        "/api/static-ips/{static_ip_id}",
        **DANGER,
    ),
    R(
        "delete_static_ip",
        "Delete a static IP",
        "Delete a static IP proxy; refused while accounts use it.",
        "DELETE",
        "/api/static-ips/{static_ip_id}",
        **DANGER,
    ),
    R(
        "check_static_ip",
        "Check a static IP",
        "Test a static IP proxy now: its exit IP and latency.",
        "POST",
        "/api/static-ips/{static_ip_id}/check",
    ),
    R(
        "get_instruments_status",
        "Instrument master status",
        "Which brokers' instrument lists are loaded, for which day, and when they refresh.",
        "GET",
        "/api/instruments/status",
        **RO,
    ),
    R(
        "refresh_instruments",
        "Refresh instruments",
        "Download the instrument master again, for one broker or all.",
        "POST",
        "/api/instruments/refresh",
    ),
    R(
        "search_instruments",
        "Search instruments",
        "Find instruments by name or symbol in every segment, Delta Exchange (DELTA_FO) included, e.g. "
        "'NIFTY 26000 CE' or 'BTC'. Returns keys, symbols, expiries, strikes and lot sizes (at most limit, "
        "truncated when there were more); get_instrument has one key's broker symbols and contract details.",
        "GET",
        "/api/instruments/search",
        **RO,
    ),
    R(
        "list_instrument_days",
        "Instrument days",
        "The days whose instrument lists are stored.",
        "GET",
        "/api/instruments/days",
        **RO,
    ),
    R(
        "list_underlyings",
        "Underlyings",
        "Underlyings with options or futures (and cash), by segment: NSE_FO, BSE_FO, MCX_FO, NSE_EQ, BSE_EQ or "
        "DELTA_FO (Delta Exchange: BTC, ETH and other crypto perpetuals; strategies trade BTC and ETH). Without "
        "segment: the Indian segments, plus Delta Exchange's matches when q is given. q searches names. Returns "
        "offset, limit and next_offset: pass offset=next_offset for the next page.",
        "GET",
        "/api/instruments/underlyings",
        **RO,
    ),
    R(
        "list_expiries",
        "Expiries",
        "An underlying's option or future expiries with days to expiry, monthly flag and strike count. Works for "
        "NSE, BSE and MCX F&O and for Delta Exchange (BTC, ETH: segment DELTA_FO, or leave segment out; daily, "
        "weekly and monthly expiries at 17:30 IST).",
        "GET",
        "/api/instruments/expiries",
        **RO,
    ),
    R(
        "list_contract_overrides",
        "Contract overrides",
        "The owner's lot size and largest-order overrides per underlying and expiry. They win over the daily "
        "contract files for order splitting, strategy sizing and every instrument list; active is false once "
        "the expiry has passed (unless it applies to later expiries too).",
        "GET",
        "/api/contract-overrides",
        **RO,
    ),
    R(
        "create_contract_override",
        "Add a contract override",
        "Set your own lot size and/or largest order (units, the exchange's freeze limit) for an underlying's "
        "options, futures or both on one expiry, or on that expiry and every later one (onward). Use it when the "
        "exchange changes a lot size or freeze limit before the contract files show it.",
        "POST",
        "/api/contract-overrides",
        **DANGER,
    ),
    R(
        "update_contract_override",
        "Change a contract override",
        "Replace a contract override's underlying, expiry, lot size, largest order or note.",
        "PUT",
        "/api/contract-overrides/{override_id}",
        **DANGER,
    ),
    R(
        "delete_contract_override",
        "Remove a contract override",
        "Remove a contract override; the contracts go back to the contract files' lot size and limit.",
        "DELETE",
        "/api/contract-overrides/{override_id}",
        **DANGER,
    ),
    R(
        "get_option_chain",
        "Option chain",
        "An underlying's option chain for one expiry (nearest by default): each strike with the call's and the "
        "put's instrument key and symbol. NSE, BSE and MCX F&O and Delta Exchange (BTC, ETH). around (a price) "
        "with strikes lists only the strikes nearest it; brokers adds those brokers' symbols.",
        "GET",
        "/api/instruments/chain",
        **RO,
    ),
    R(
        "list_futures",
        "Futures",
        "An underlying's futures contracts. For BTC and ETH on Delta Exchange the perpetual (BTCUSD, ETHUSD) "
        "comes first.",
        "GET",
        "/api/instruments/futures",
        **RO,
    ),
    R(
        "resolve_instrument",
        "Resolve an instrument",
        "The instrument for an underlying, expiry, type (CE, PE or FUT) and strike, or for a cash or index symbol "
        "with its segment. BTC and ETH resolve on Delta Exchange (FUT is the perpetual).",
        "GET",
        "/api/instruments/resolve",
        **RO,
    ),
    R(
        "get_instrument_by_token",
        "Instrument by token",
        "The instrument for an exchange segment and token; for DELTA_FO the token is Delta's product id.",
        "GET",
        "/api/instruments/by-token",
        **RO,
    ),
    R(
        "get_instrument_by_broker_symbol",
        "Instrument by broker symbol",
        "The instrument a broker's own symbol or token names; broker delta takes Delta's product symbol (e.g. "
        "BTCUSD) or product id.",
        "GET",
        "/api/instruments/by-broker-symbol",
        **RO,
    ),
    R(
        "get_symbol_formats",
        "Broker symbol formats",
        "How each broker writes symbols, with examples.",
        "GET",
        "/api/instruments/formats",
        **RO,
    ),
    R(
        "get_instrument",
        "Instrument details",
        "One instrument by its key, with each broker's symbol and token.",
        "GET",
        "/api/instruments/{key}",
        **RO,
    ),
    R(
        "get_stream_status",
        "Data stream status",
        "The live data stream: running or not, accounts, instruments, ticks and limits.",
        "GET",
        "/api/streams/live/status",
        **RO,
    ),
    R(
        "control_stream",
        "Start or stop the data stream",
        "start or stop the live data stream, or auto to follow the schedule. Stopping it stops prices for the "
        "strategies and the leg handler.",
        "POST",
        "/api/streams/live/control",
        **DANGER,
    ),
    R(
        "list_live_instruments",
        "Streamed instruments",
        "Instruments the stream is subscribed to now.",
        "GET",
        "/api/streams/live/instruments",
        **RO,
    ),
    R(
        "get_live_candles",
        "Live candles",
        "Today's closed minute candles of a streamed instrument.",
        "GET",
        "/api/streams/live/candles",
        **RO,
    ),
    R(
        "get_live_greeks",
        "Live greeks",
        "An option's greeks by minute from the stream.",
        "GET",
        "/api/streams/live/greeks",
        **RO,
    ),
    R(
        "get_dashboard_ticker",
        "Dashboard price strip",
        "The symbols and ATM straddles shown in the Dashboard's live price strip (the defaults until saved).",
        "GET",
        "/api/ticker",
        **RO,
    ),
    R(
        "update_dashboard_ticker",
        "Change the dashboard price strip",
        "Set what the Dashboard's live price strip shows, in order: items of kind symbol (instrument key and "
        "label) or straddle (segment, underlying, expiry or nearest).",
        "PUT",
        "/api/ticker",
    ),
    R(
        "reset_dashboard_ticker",
        "Reset the dashboard price strip",
        "Go back to the default symbols and straddles in the Dashboard's price strip.",
        "DELETE",
        "/api/ticker",
        **DANGER,
    ),
    R(
        "list_streamed_symbols",
        "Streamed symbols and straddles",
        "Everything the stream carries today for the price strip: indices, stocks and ETFs, futures and crypto, "
        "and the underlyings and expiries whose calls and puts are both streamed (ATM straddles).",
        "GET",
        "/api/ticker/universe",
        **RO,
    ),
    R(
        "search_ticker_symbols",
        "Search symbols for the price strip",
        "Search the instrument master for the price strip; each result says whether the stream carries it.",
        "GET",
        "/api/ticker/search",
        **RO,
    ),
    R(
        "list_ticker_straddles",
        "Live ATM straddles",
        "Underlyings and expiries whose calls and puts are both streamed, for ATM straddles.",
        "GET",
        "/api/ticker/straddles",
        **RO,
    ),
    R(
        "list_stream_selections",
        "Stream selections",
        "What the stream subscribes to besides the strategies' own needs.",
        "GET",
        "/api/streams/selections",
        **RO,
    ),
    R(
        "create_stream_selection",
        "Add a stream selection",
        "Add underlyings, stock lists, options and futures for the stream to subscribe to.",
        "POST",
        "/api/streams/selections",
    ),
    R(
        "update_stream_selection",
        "Change a stream selection",
        "Change a stream selection.",
        "PATCH",
        "/api/streams/selections/{selection_id}",
    ),
    R(
        "delete_stream_selection",
        "Delete a stream selection",
        "Delete a stream selection.",
        "DELETE",
        "/api/streams/selections/{selection_id}",
        **DANGER,
    ),
    R(
        "order_stream_selections",
        "Order stream selections",
        "Set the order of the stream selections by id.",
        "POST",
        "/api/streams/selections/order",
    ),
    R(
        "get_stream_catalog",
        "Stream catalog",
        "Underlyings, segments and stock lists a selection can use.",
        "GET",
        "/api/streams/catalog",
        **RO,
    ),
    R(
        "list_stock_lists",
        "Stock lists",
        "Stock lists (index constituents and your own).",
        "GET",
        "/api/streams/universes",
        **RO,
    ),
    R(
        "get_stock_list",
        "Stock list",
        "One stock list with its instruments.",
        "GET",
        "/api/streams/universes/{key}",
        **RO,
    ),
    R(
        "create_stock_list",
        "Add a stock list",
        "Add your own stock list of instrument keys.",
        "POST",
        "/api/streams/universes",
    ),
    R(
        "update_stock_list",
        "Change a stock list",
        "Rename a stock list or change its instruments.",
        "PATCH",
        "/api/streams/universes/{key}",
    ),
    R(
        "delete_stock_list",
        "Delete a stock list",
        "Delete your own stock list.",
        "DELETE",
        "/api/streams/universes/{key}",
        **DANGER,
    ),
    R(
        "refresh_stock_lists",
        "Refresh stock lists",
        "Download the index constituent lists again.",
        "POST",
        "/api/streams/universes/refresh",
    ),
    R(
        "preview_stream",
        "Preview a stream selection",
        "What a draft selection would subscribe to, with live quotes when asked.",
        "POST",
        "/api/streams/preview",
        **RO,
    ),
    R(
        "get_market_data_settings",
        "Market data settings",
        "Settings → Market data: candle and tick retention, open interest, greeks, stale limits and history downloads.",
        "GET",
        "/api/settings/market-data",
        **RO,
    ),
    R(
        "set_market_data_settings",
        "Change market data settings",
        "Change Settings → Market data; fields not sent keep their value.",
        "PUT",
        "/api/settings/market-data",
    ),
    R(
        "get_history_status",
        "History status",
        "Historical candle downloads: the last run, what is stored and what runs next.",
        "GET",
        "/api/history/status",
        **RO,
    ),
    R(
        "control_history",
        "Run or stop history download",
        "run the historical candle download now, or stop it.",
        "POST",
        "/api/history/control",
    ),
    R(
        "list_history_instruments",
        "Stored history",
        "Instruments with stored minute candles, their range and size.",
        "GET",
        "/api/history/instruments",
        **RO,
    ),
    R(
        "delete_history",
        "Delete stored history",
        "Delete stored candles of one instrument (pass key without scope) or of every instrument no longer wanted "
        "(pass scope='unwanted' without key). Refused for instruments a running strategy needs.",
        "DELETE",
        "/api/history/instruments",
        **DANGER,
    ),
    R(
        "list_continuous_series",
        "Continuous futures",
        "Underlyings with a stored continuous futures series.",
        "GET",
        "/api/history/continuous",
        **RO,
    ),
    R(
        "get_daily_candles",
        "Daily candles",
        "Stored daily bars (from 1 Jan 2023) of an index or NSE stock, by underlying name or key, newest limit "
        "rows. The history download fills and updates them.",
        "GET",
        "/api/history/daily",
        **RO,
    ),
    R(
        "get_candles",
        "Candles",
        "Minute candles of one instrument key, stored history then today's. Use limit or a range.",
        "GET",
        "/api/candles",
        **RO,
    ),
    R(
        "get_continuous_candles",
        "Continuous future candles",
        "Minute candles of an underlying's continuous future (rank 1 = nearest).",
        "GET",
        "/api/candles/continuous",
        **RO,
    ),
    R(
        "get_straddle_candles",
        "Straddle candles",
        "Minute candles of an underlying's ATM straddle for one expiry.",
        "GET",
        "/api/candles/straddle",
        **RO,
    ),
    R(
        "count_unread_updates",
        "Unread updates",
        "How many updates are unread.",
        "GET",
        "/api/updates/unread-count",
        **RO,
    ),
    R(
        "mark_updates_read",
        "Mark updates read",
        "Mark updates read by id, or all of them.",
        "POST",
        "/api/updates/read",
    ),
    R(
        "get_telegram_settings",
        "Telegram settings",
        "Settings → Telegram: whether it sends, the chat and which update levels.",
        "GET",
        "/api/settings/telegram",
        **RO,
    ),
    R(
        "set_telegram_settings",
        "Change Telegram settings",
        "Change the bot token, chat, update levels or turn Telegram on or off; omitted fields keep their stored "
        "values. control lets the bot answer commands in the chat: read (status, strategies, problems, accounts) "
        "or act (also start and stop strategies, pause entries, log in and the kill switch, each confirmed with a "
        "button); control_users are the Telegram user IDs allowed besides the private chat's own. Changing "
        "control or control_users requires a browser sign-in.",
        "PUT",
        "/api/settings/telegram",
        **DANGER,
    ),
    R(
        "find_telegram_chats",
        "Find Telegram chats",
        "Chats that recently messaged the bot, to pick chat_id from.",
        "POST",
        "/api/settings/telegram/chats",
    ),
    R(
        "send_telegram_test",
        "Send a Telegram test",
        "Send a test message to the chat.",
        "POST",
        "/api/settings/telegram/test",
    ),
    R(
        "get_pinned_accounts",
        "Pinned accounts",
        "The broker accounts pinned to the front of the dashboard's account cards, in order.",
        "GET",
        "/api/monitor/pins",
        **RO,
    ),
    R(
        "set_pinned_accounts",
        "Pin accounts",
        "Replace the pinned dashboard accounts with account_ids, in the order to show them. An empty list unpins all.",
        "PUT",
        "/api/monitor/pins",
    ),
    R(
        "get_funds_settings",
        "Funds display setting",
        "Settings → Funds: whether Delta balances and P&L show in INR or USD, and the rate.",
        "GET",
        "/api/settings/funds",
        **RO,
    ),
    R(
        "set_funds_settings",
        "Change funds display",
        "Show Delta balances and P&L in INR (converted) or USD.",
        "PUT",
        "/api/settings/funds",
    ),
    R(
        "get_schedule_settings",
        "Job times",
        "Settings → Schedules: the times of scheduled jobs (logins, stream, history, trade book).",
        "GET",
        "/api/settings/schedules",
        **RO,
    ),
    R(
        "set_schedule_settings",
        "Change job times",
        "Change scheduled job times (HH:MM IST by job name).",
        "PUT",
        "/api/settings/schedules",
        **DANGER,
    ),
    R(
        "get_position_check_settings",
        "Position check settings",
        "Settings → Position check: whether the leg handler compares each account's broker positions with its "
        "legs, how often, how many differing reads raise an alert, and the quiet time after our own fills.",
        "GET",
        "/api/settings/position-check",
        **RO,
    ),
    R(
        "get_usage_statistics_settings",
        "Usage statistics",
        "Settings → Usage statistics: whether anonymous broker speed and usage statistics are sent to Volrix "
        "every hour, the random instance ID, and the last "
        "report sent (or the one waiting). install_count is the separate daily install count. "
        "Read only: change it on the website.",
        "GET",
        "/api/settings/telemetry",
        **RO,
    ),
    R(
        "set_position_check_settings",
        "Change position check",
        "Turn the broker position check on or off, or change every_seconds (5-300), reads (1-10), "
        "settle_seconds (0-120), max_age_seconds (0-60) or unreadable_reads (1-60). The leg handler uses "
        "new values at once.",
        "PUT",
        "/api/settings/position-check",
        **DANGER,
    ),
    R(
        "get_domain",
        "Domain",
        "Settings → Domain: the domain or subdomain Caddy serves Volrix Trade on with HTTPS, when it was linked, "
        "and the public URL broker redirect URLs use (https://<domain>, or PUBLIC_URL when none is linked).",
        "GET",
        "/api/settings/domain",
        **RO,
    ),
    R(
        "link_domain",
        "Link a domain",
        "Serve Volrix Trade on a domain or subdomain the owner controls (e.g. trade.example.com). Its A record must "
        "point at this server's public IP and ports 80 and 443 must be open; Caddy gets a Let's Encrypt certificate "
        "on the first visit. Broker redirect URLs change to https://<domain>/connect/<broker>, so the owner must "
        "update them in each broker's API app. Run check_domain afterwards.",
        "PUT",
        "/api/settings/domain",
        **DANGER,
    ),
    R(
        "unlink_domain",
        "Unlink the domain",
        "Stop serving Volrix Trade on the linked domain. Anyone using that address loses access and broker redirect "
        "URLs go back to PUBLIC_URL.",
        "DELETE",
        "/api/settings/domain",
        **DANGER,
    ),
    R(
        "check_domain",
        "Check the domain",
        "Check the linked domain: whether Caddy is running, where its DNS points compared with this server's public "
        "IP, and whether https://<domain> answers with a valid certificate (the first check can take up to a "
        "minute while Caddy gets it).",
        "POST",
        "/api/settings/domain/check",
    ),
    R(
        "get_market_calendar",
        "Market calendar",
        "Holidays, special sessions, expiries and your changes for the coming days.",
        "GET",
        "/api/calendar",
        **RO,
    ),
    R(
        "get_segment_day",
        "Segment day",
        "One segment's sessions on one date.",
        "GET",
        "/api/calendar/day/{segment}/{day}",
        **RO,
    ),
    R(
        "sync_market_calendar",
        "Sync the market calendar",
        "Fetch holidays, special sessions and expiries from Volrix now.",
        "POST",
        "/api/calendar/sync",
    ),
    R(
        "get_auto_login_plan",
        "Automatic login plan",
        "Which accounts log in automatically on a date and when.",
        "GET",
        "/api/calendar/auto-login",
        **RO,
    ),
    R(
        "list_calendar_overrides",
        "Calendar changes",
        "Your changes to the market calendar.",
        "GET",
        "/api/calendar/overrides",
        **RO,
    ),
    R(
        "create_calendar_override",
        "Add a calendar change",
        "Close segments on a date (action close) or open them with sessions (action open).",
        "POST",
        "/api/calendar/overrides",
        **DANGER,
    ),
    R(
        "update_calendar_override",
        "Change a calendar change",
        "Change one of your calendar changes.",
        "PUT",
        "/api/calendar/overrides/{override_id}",
        **DANGER,
    ),
    R(
        "delete_calendar_override",
        "Remove a calendar change",
        "Remove one of your calendar changes.",
        "DELETE",
        "/api/calendar/overrides/{override_id}",
        **DANGER,
    ),
    R(
        "list_extra_trading_days",
        "Extra trading days",
        "Dates you added as trading days.",
        "GET",
        "/api/calendar/trading-days",
        **RO,
    ),
    R(
        "add_trading_day",
        "Add a trading day",
        "Add a trading day (e.g. a special Saturday session) for segments.",
        "POST",
        "/api/calendar/trading-days",
        **DANGER,
    ),
    R(
        "remove_trading_day",
        "Remove a trading day",
        "Remove a trading day you added.",
        "DELETE",
        "/api/calendar/trading-days/{day}",
        **DANGER,
    ),
    R(
        "get_default_hours",
        "Default hours",
        "The default sessions per segment for a date.",
        "GET",
        "/api/calendar/default-hours/{day}",
        **RO,
    ),
    R(
        "get_market_hours",
        "Market hours",
        "The regular session hours per segment.",
        "GET",
        "/api/calendar/hours",
        **RO,
    ),
    R(
        "set_market_hours",
        "Change market hours",
        "Change the regular session hours per segment.",
        "PUT",
        "/api/calendar/hours",
        **DANGER,
    ),
    R(
        "change_market_day",
        "Change a market day",
        "Set each segment on a date to follow the calendar, open with hours, or closed.",
        "PUT",
        "/api/calendar/days/{day}",
        **DANGER,
    ),
    R(
        "create_strategy",
        "Create a strategy",
        "Create a strategy from code, parameters and execution settings; it is saved stopped. To build a new "
        "strategy or backtest one, use volrix.ai's MCP server (https://mcp.volrix.ai/mcp); if it isn't connected, ask the user "
        "to connect it, then import the strategy with import_volrix_strategy. Run check_strategy_code first. params.segment is NSE_FO, BSE_FO, MCX_FO, NSE_EQ or DELTA_FO (BTC and ETH; "
        "left out it follows the symbol). Accounts: a BTC or ETH strategy takes only Delta Exchange accounts and "
        "the Paper account, any other strategy any account but a Delta Exchange one; without accounts it gets the "
        "Paper account only, which simulates and places no real orders. A 422 names each wrong field in fields. "
        "get_guide topics strategy_code, examples and create_and_run explain the code, the parameters and the "
        "workflow.",
        "POST",
        "/api/strategies",
    ),
    R(
        "update_strategy",
        "Change a strategy",
        "Change a strategy's name, description, code, class, parameters (symbol, timeframe, run days…), execution "
        "settings or autorun. Code, parameters, execution and accounts can't change while it runs. execution merges "
        "with what is stored. Same rules as create_strategy for segment and accounts.",
        "PUT",
        "/api/strategies/{strategy_id}",
        **DANGER,
    ),
    R(
        "check_strategy_code",
        "Check strategy code",
        "Check strategy code without saving it: ok, the class, errors and warnings with their lines, and what it "
        "detected (default parameters from a run call in the code, a MultiStrategy's symbols). get_guide topic "
        "strategy_code describes this instance's SDK and examples has complete strategies.",
        "POST",
        "/api/strategies/check",
        **RO,
    ),
    R(
        "delete_strategy",
        "Delete a strategy",
        "Delete a stopped strategy with no open legs.",
        "DELETE",
        "/api/strategies/{strategy_id}",
        **DANGER,
    ),
    R(
        "restart_strategy",
        "Restart a strategy",
        "Stop and start a strategy again; it keeps managing its open legs unless fresh=true.",
        "POST",
        "/api/strategies/{strategy_id}/restart",
        **DANGER,
    ),
    R(
        "list_strategy_runs",
        "Strategy runs",
        "A strategy's newest 50 runs with state, mode and times.",
        "GET",
        "/api/strategies/{strategy_id}/runs",
        **RO,
    ),
    R(
        "get_strategy_state",
        "Strategy saved state",
        "A strategy's saved variables and continuation state in Redis (what a non-fresh start restores).",
        "GET",
        "/api/strategies/{strategy_id}/state",
        **RO,
    ),
    R(
        "get_strategy_services",
        "Strategy services",
        "Whether the strategy supervisor and the leg handler answer, with their runs and legs.",
        "GET",
        "/api/strategies/services",
        **RO,
    ),
    R(
        "get_strategies_pnl",
        "Strategies' P&L",
        "Every strategy's P&L for a day from entry, minute by minute, optionally on one account. In "
        "each point day_booked and day_open are the part made that day, null when it wasn't recorded.",
        "GET",
        "/api/strategies/pnl",
        **RO,
    ),
    R(
        "get_strategy_pnl",
        "Strategy P&L",
        "One strategy's P&L for a day from entry, minute by minute, optionally on one account. In "
        "each point day_booked and day_open are the part made that day, null when it wasn't recorded.",
        "GET",
        "/api/strategies/{strategy_id}/pnl",
        **RO,
    ),
    R(
        "square_off_strategy_account",
        "Square off a strategy on one account",
        "Exit every open leg of one strategy on one account only.",
        "POST",
        "/api/strategies/{strategy_id}/accounts/{account_id}/squareoff",
        **DANGER,
    ),
    R(
        "set_leg_risk",
        "Set leg stop-loss, target, or trailing stop",
        "Replace a leg's stop-loss, target, or trailing stop rules (sl, target, trail); resting broker stop-loss "
        "orders follow.",
        "POST",
        "/api/legs/{uid}/risk",
        **DANGER,
    ),
    R(
        "reenter_leg",
        "Re-enter a leg",
        "Enter an ended leg again now. The strategy must be running.",
        "POST",
        "/api/legs/{uid}/reenter",
        **DANGER,
    ),
    R(
        "stop_leg_reentry",
        "Stop a leg's re-entry",
        "Stop a leg's waiting re-entry and cancel its wait.",
        "POST",
        "/api/legs/{uid}/stop-reentry",
        **DANGER,
    ),
    R(
        "list_volrix_accounts",
        "Volrix accounts",
        "Connected volrix.ai accounts strategies can be imported from.",
        "GET",
        "/api/volrix/accounts",
        **RO,
    ),
    R(
        "disconnect_volrix_account",
        "Disconnect a Volrix account",
        "Disconnect a volrix.ai account.",
        "DELETE",
        "/api/volrix/accounts/{account_id}",
        **DANGER,
    ),
    R(
        "list_volrix_strategies",
        "Volrix strategies",
        "Strategies saved in a connected volrix.ai account.",
        "GET",
        "/api/volrix/accounts/{account_id}/strategies",
        **RO,
    ),
    R(
        "get_volrix_strategy_draft",
        "Draft from Volrix",
        "A Volrix strategy turned into a draft to review before creating it.",
        "GET",
        "/api/volrix/accounts/{account_id}/strategies/{strategy_id}/draft",
        **RO,
    ),
    R(
        "import_volrix_strategy",
        "Import from Volrix",
        "Create a strategy here from a strategy in a connected volrix.ai account.",
        "POST",
        "/api/volrix/accounts/{account_id}/strategies/{strategy_id}/import",
    ),
    R(
        "list_volrix_chat_actions",
        "Actions from Volrix chat",
        "The log of every call Volrix chat made through a connected Volrix account, newest first: time, Volrix "
        "account email, tool, a short argument summary and the outcome.",
        "GET",
        "/api/volrix/chat/actions",
        **RO,
    ),
    R(
        "draft_strategy_from_file",
        "Draft from a Volrix file",
        "Drafts from the text of an exported Volrix strategy file, to review before creating them.",
        "POST",
        "/api/volrix/drafts/file",
        **RO,
    ),
    R(
        "draft_strategy_from_link",
        "Draft from a Volrix link",
        "Drafts from a shared volrix.ai strategy link.",
        "POST",
        "/api/volrix/drafts/link",
        **RO,
    ),
    R(
        "get_system_status",
        "System status",
        "The machine's CPU, memory and disk, each service's process, Redis, NATS and data sizes.",
        "GET",
        "/api/system",
        **RO,
    ),
    R(
        "get_pnl_scopes",
        "P&L history scopes",
        "Accounts, strategies and pairs with recorded P&L history, and their date ranges.",
        "GET",
        "/api/pnl/scopes",
        **RO,
    ),
    R(
        "get_underlying_price",
        "Underlying price",
        "An index's or continuous future's closes, to compare with the MTM series.",
        "GET",
        "/api/pnl/price",
        **RO,
    ),
    R(
        "get_performance_scopes",
        "Trade book scopes",
        "Strategies and accounts with trades, the last build and how many closed legs await it.",
        "GET",
        "/api/performance/scopes",
        **RO,
    ),
    R(
        "list_api_tokens",
        "API tokens",
        "API tokens (names, created, last used); never the token itself.",
        "GET",
        "/api/tokens",
        **RO,
    ),
    R(
        "list_sign_in_sessions",
        "Signed-in sessions",
        "Browsers signed in to Volrix: device, IP, when each signed in and was last used, whether it passed "
        "two-factor, and which is the current one. API tokens are listed by list_api_tokens instead.",
        "GET",
        "/api/auth/sessions",
        **RO,
    ),
    R(
        "revoke_sign_in_session",
        "Sign out a session",
        "Sign out one signed-in browser by its session id from list_sign_in_sessions; it must sign in again.",
        "DELETE",
        "/api/auth/sessions/{session_id}",
        **DANGER,
    ),
    R(
        "revoke_other_sign_in_sessions",
        "Sign out other sessions",
        "Sign out every signed-in browser except the one making the call. Over MCP with an API token that is "
        "every browser session.",
        "POST",
        "/api/auth/sessions/revoke-others",
        **DANGER,
    ),
    R(
        "get_two_factor_status",
        "Two-factor sign-in",
        "Whether signing in needs an authenticator code, since when, and how many recovery codes are left. "
        "Turning it on or off is done in Settings > Account on the website.",
        "GET",
        "/api/auth/2fa",
        **RO,
    ),
]

NOT_EXPOSED = {
    ("GET", "/api/setup/status"),
    ("POST", "/api/setup"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/auth/me"),
    ("POST", "/api/auth/password"),
    ("POST", "/api/auth/login/verify"),
    ("POST", "/api/auth/2fa/setup"),
    ("POST", "/api/auth/2fa/enable"),
    ("POST", "/api/auth/2fa/disable"),
    ("POST", "/api/auth/2fa/recovery-codes"),
    ("POST", "/api/tokens"),
    ("POST", "/api/tokens/{token_id}/revoke"),
    ("GET", "/api/oauth/authorize"),
    ("POST", "/api/oauth/authorize"),
    ("POST", "/api/accounts/{account_id}/credentials/reveal"),
    ("POST", "/api/broker-login/callback"),
    ("POST", "/api/volrix/connect"),
    ("POST", "/api/volrix/callback"),
    ("PUT", "/api/volrix/accounts/{account_id}/chat"),
    ("GET", "/api/monitor/stream"),
    ("GET", "/api/ticker/stream"),
    ("GET", "/api/mcp"),
    ("POST", "/api/mcp"),
    ("DELETE", "/api/mcp"),
    ("OPTIONS", "/api/mcp"),
    ("GET", "/api/health"),
    ("PUT", "/api/settings/telemetry"),
    ("PUT", "/api/settings/telemetry/install"),
    ("POST", "/api/settings/telemetry/reset-id"),
}


def _resolve(node: Any, comps: dict[str, Any], seen: frozenset[str] = frozenset()) -> Any:
    if isinstance(node, list):
        return [_resolve(item, comps, seen) for item in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str):
        name = ref.rsplit("/", 1)[-1]
        if name in seen:
            return {"type": "object"}
        return _resolve(comps.get(name, {}), comps, seen | {name})
    return {
        key: _resolve(value, comps, seen)
        for key, value in node.items()
        if not (key == "title" and isinstance(value, str))
    }


def _object(schema: dict[str, Any]) -> dict[str, Any]:
    options = schema.get("anyOf")
    if isinstance(options, list):
        real = [option for option in options if option.get("type") != "null"]
        if len(real) == 1:
            return real[0]
    return schema


def shape_of(spec: dict[str, Any], route: Route) -> Shape | None:
    op = spec.get("paths", {}).get(route.path, {}).get(route.method.lower())
    if op is None:
        return None
    comps = spec.get("components", {}).get("schemas", {})
    props: dict[str, Any] = {}
    required: list[str] = []
    path_names: list[str] = []
    query_names: list[str] = []
    for param in op.get("parameters", []):
        where = param.get("in")
        if where not in ("path", "query"):
            continue
        name = param["name"]
        schema = _resolve(param.get("schema", {}), comps)
        if param.get("description"):
            schema = {**schema, "description": param["description"]}
        props[name] = schema
        (path_names if where == "path" else query_names).append(name)
        if where == "path" or param.get("required"):
            required.append(name)
    body_names: list[str] = []
    whole = False
    request_body = op.get("requestBody") or {}
    content = (request_body.get("content") or {}).get("application/json")
    if content is not None:
        body = _object(_resolve(content.get("schema", {}), comps))
        fields = body.get("properties")
        if isinstance(fields, dict) and fields and not set(fields) & set(props):
            props.update(fields)
            body_names = list(fields)
            if request_body.get("required"):
                required.extend(name for name in body.get("required", []) if name in fields)
        else:
            props["body"] = body
            whole = True
            if request_body.get("required"):
                required.append("body")
    return Shape(
        schema={"type": "object", "properties": props, "required": required, "additionalProperties": False},
        path_names=tuple(path_names),
        query_names=tuple(query_names),
        body_names=tuple(body_names),
        whole_body=whole,
        has_body=content is not None,
        required=tuple(required),
    )


def _allows_null(prop: Any) -> bool:
    if not isinstance(prop, dict):
        return False
    kind = prop.get("type")
    if kind == "null" or (isinstance(kind, list) and "null" in kind):
        return True
    for key in ("anyOf", "oneOf"):
        options = prop.get(key)
        if isinstance(options, list) and any(
            isinstance(option, dict) and option.get("type") == "null" for option in options
        ):
            return True
    return False


def request_of(route: Route, shape: Shape, arguments: dict[str, Any]) -> tuple[str, dict[str, Any], Any]:
    path = route.path
    for name in shape.path_names:
        path = path.replace("{" + name + "}", quote(str(arguments[name]), safe=""))
    query = {name: arguments[name] for name in shape.query_names if arguments.get(name) is not None}
    body: Any = None
    if shape.whole_body:
        body = arguments.get("body")
        if body is None and shape.has_body:
            body = {}
    elif shape.has_body:
        props = shape.schema.get("properties") or {}
        body = {
            name: arguments[name]
            for name in shape.body_names
            if name in arguments and (arguments[name] is not None or _allows_null(props.get(name)))
        }
    return path, query, body
