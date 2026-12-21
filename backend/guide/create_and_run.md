# Creating and running a strategy

A new strategy is built and backtested on volrix.ai, through its MCP server (`https://mcp.volrix.ai/mcp`); if
it isn't connected, ask the user to connect it. Bring the strategy here with
`import_volrix_strategy`, or with the steps below when the user already has the code.

## 1. Check the code: `check_strategy_code`

Pass `code` (and `class_name` when the file has more than one class). It saves nothing and returns
`ok`, the `class_name` it found, `errors` and `warnings` (each with its line), and an `outline` with
what it detected (default parameters from a run call at the end of the code, a MultiStrategy's
symbols). Fix every error
before creating; `create_strategy` refuses code that fails the check.

## 2. Save it: `create_strategy`

| Argument | What to send |
|---|---|
| `name` | Up to 80 characters |
| `description` | Optional, up to 2000 characters |
| `code`, `class_name` | The checked code and its class |
| `params.symbol` | The underlying: NIFTY, BANKNIFTY, SENSEX, CRUDEOIL, a stock, BTC or ETH |
| `params.segment` | `NSE_FO`, `BSE_FO`, `MCX_FO`, `NSE_EQ` or `DELTA_FO`; leave it out and it follows the symbol (see `accounts_and_markets`) |
| `params.timeframe` | Candle minutes: 1, 2, 3, 5, 10, 15, 20, 25, 30, 45, 60, 75, 120 or 240 |
| `params.intraday` | true (default): square off at the session's end; false: keep positions overnight |
| `params.trading_days_by`, `params.trading_days` | `all` (default); `days` with weekdays 0 (Monday) … 6; `dte` with days to expiry (0 is expiry day; not on Delta, which picks the expiry on each leg) |
| `params.wait_for_greeks` | false (default); true waits for option Greeks to be computed for the minute before running `onCandleClose` |
| `params.extra` | Extra keyword arguments for the class's constructor (only for code whose `__init__` takes them) |
| `execution.product` | `auto` (default), `INTRADAY`, `CARRYFORWARD` or `DELIVERY`; Delta takes `auto` or `CARRYFORWARD` |
| `execution.entry_order`, `execution.exit_order` | Order type `MARKET` (default) or `LIMIT` with a buffer, and what to do when not filled, rejected or cancelled |
| `execution.levels_check` | When stop-loss and target are checked: `close` (default, on closed 1-minute candle close), `tick` (on every tick), or `broker` (main stop-loss also rests as a broker stop order; other levels checked on every tick) |
| `execution.levels_from` | The price stop-loss, target and trailing are worked out from: `close` (default), the close of the leg's last closed 1-minute candle when it enters (the candle the strategy decided on); `fill`, each account's own fill price |
| `execution.hedge_first` | false (default); true sends BUY legs first when legs enter together and holds SELL legs in an account until that account's BUY legs fill (at most 2 s) so the broker grants hedge margin |
| `accounts` | `[{"account_id": <id from list_accounts>, "multiplier": 1, "leverage": 10}]` (`leverage` is for Delta Exchange accounts only, optional); left out, the strategy gets the Paper account only |
| `autorun` | true (default) or false, see below |

The reply is the saved strategy with its `id`. A 422 names each wrong field in `fields`: fix those
fields and send the call again.

## 3. Run it: `start_strategy`, or `run_strategies` for several

- `start_strategy` with `strategy_id`. Outside market hours it waits for the market to open.
- **autorun on** (the default): a started strategy runs every trading day of its schedule until it
  is stopped. **autorun off**: start runs its next session only, then it stops by itself.
  Change it with `set_strategy_autorun`.
- **fresh**: `fresh=true` discards the saved state and the adoption of earlier legs, so the
  strategy starts as new. Without it (the default) a restarted strategy continues managing its
  open legs.
- `run_strategies` starts, stops, stops with square-off, pauses or resumes entries on a list of
  strategy ids, each with its own result.
- `stop_strategy` stops it; its open legs stay protected by their stops unless `square_off=true`
  exits them. `set_strategy_entries` pauses new entries without stopping.

Starting a strategy that has a real account linked trades real money: confirm with the user first.

## Changing a strategy

- `update_strategy` changes name, description, code, parameters, execution or autorun. Code,
  parameters, execution and accounts can't change while it runs: stop it first.
- `add_strategy_account`, `update_strategy_account` (multiplier, leverage, enabled) and
  `remove_strategy_account` work while it runs; they apply from its next entry, and open legs
  keep their size.

## Schedule

- `get_strategy_schedule` shows which strategies run on each day and why others don't.
- `preview_strategy_schedule` shows the days a rule would pick before you save it.
- `set_strategy_day` runs or skips one strategy on one day; `set_strategy_days` several days;
  `set_day_for_strategies` one day for several strategies.

## Code from volrix.ai

`list_volrix_strategies`, `get_volrix_strategy_draft` and `import_volrix_strategy` bring a strategy
from the owner's Volrix account with its parameters. `draft_strategy_from_file` and
`draft_strategy_from_link` turn a file or a shared link into a draft for `create_strategy`.
