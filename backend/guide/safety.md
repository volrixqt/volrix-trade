# Safety: what places real orders

Every tool is marked in its annotations: `readOnlyHint` tools only look; `destructiveHint` tools
place, change or cancel real orders, stop trading or delete something. Volrix chat asks the user to
approve each action; any other assistant should confirm destructive calls with the user first.

## Calls that can place or change real orders

On a strategy with a real account linked (kind `live` or `live_paper`):

- `start_strategy`, `restart_strategy`, `run_strategies` (`start`): the strategy trades.
- `stop_strategy` with `square_off`, `square_off_strategy`, `square_off_strategy_account`,
  `run_strategies` (`stop_squareoff`): exit open legs at market.
- Leg actions: `exit_leg`, `exit_leg_account`, `partial_exit_leg`, `modify_leg`, `set_leg_risk`,
  `retry_leg_entry`, `reenter_leg`, `place_leg_stop_order`, `mark_leg_flat`.
- Orders: `place_order`, `modify_order`, `cancel_order`, `place_test_order`, `cancel_test_order`.
- Accounts: `square_off_account`, `square_off_everything`, `kill_switch`, `set_account_limits`,
  `resume_account_after_limit`.

On a strategy with only the Paper account (kind `paper`) the same calls simulate and reach no
broker.

## Stopping everything

`kill_switch` stops the strategies trading on every account or on chosen ones and, with action
`stop_squareoff`, exits their open legs. Call it without `confirm` first: it returns the plan.
Show the plan to the user, then call it again with `confirm=true`. `pause_all_entries` stops new
entries everywhere while open legs stay protected.

## Max loss and max target per account (BETA)

This feature is in BETA. Tell the user so when you set it up, and to keep watching the account.

`set_account_limits` gives an account a daily max loss and max target in INR. For Delta they are in INR
or USD, as the user chose in Settings: check `currency` in `get_account_limits` first, and send it with
the amounts. When the account's strategy P&L reaches one, Volrix by itself:

1. marks the account as stopped, so no strategy can enter there for the rest of the day;
2. cancels entries that aren't filled, and exits whatever fills before the cancel arrives;
3. exits every strategy position there at market. Sold legs are bought back first; a bought leg on the
   same underlying is sold only after they are closed. A position whose market is closed is exited
   when it opens.

Each exit is sent once and never again by itself, whatever exit retries the strategy has. If it fails,
the user gets a critical alert: the position is still open, and its stop-loss, target and strategy no
longer exit it. `not_closed` lists these. Check the position at the broker, then use
`exit_leg_account`, or `mark_leg_flat` if it is already closed there. A bought leg that waits for a
sold leg that failed to close stays open too, with its own alert.

Only that account stops. Strategies keep running and trade on their other accounts as usual; on the
stopped account their entries are refused and logged.

The P&L counts open and booked profit of every strategy on the account, before charges. Orders placed
by hand aren't counted or closed. Exits fill at market, so the final P&L can pass the limit.

The leg handler checks the P&L about four times a second, on the server, with the latest price it has
received. It acts once the P&L has stayed past the limit for one second; if the P&L comes back sooner,
the second starts again at the next crossing. A price seen only once doesn't count by itself: a second
price or the bid and ask have to agree, or 10 seconds have to pass with neither. Prices that arrive
while a market is closed never trigger it.
If live prices stop, it keeps checking with the last ones, so the limit can't react until prices
return. When an open position has no price at all, the limits aren't checked and `pnl` is null.

`count_from` decides how a position held since an earlier day counts:

- `today` (the default): only today's move, from the previous day's close. A slow loss over several
  days may never reach the limit, so a positional strategy still needs its own stop.
- `entry`: its whole P&L since entry, so an old loss or profit can reach the limit today.

Positions opened today count from entry either way. When a limit is hit, positional trades on the
account are closed too, whichever is chosen. `estimated` names contracts whose previous close wasn't
found; they count from the first price Volrix had for them today.

`today_stop` and `today_target` move the limits for today only. They are P&L levels, not amounts: a
`today_stop` of 5000 protects a profit of 5000, -3000 stops at a loss of 3000, 0 is break-even. Send
null to remove one; leave it out to keep it. The next day `max_loss` and `max_profit` apply again.
They don't trail: they stay where they are set.

The account trades again the next day by itself. To trade again the same day, move, raise or remove
the limit, then call `resume_account_after_limit`. It is refused while exits are going out or while a
position whose exit failed is still open. Resuming keeps a position that was only waiting for its closed
market to open: it isn't exited, and its own stop and strategy look after it again.
`get_account_limits` shows the P&L counted and whether the account is stopped.

## Before going live

1. `check_strategy_code` passes, and the strategy ran a session on the Paper account.
2. The real account is logged in (`list_accounts`, `check_broker_session`) and has funds
   (`get_account_funds`).
3. The multiplier is what the user asked for (`list_strategy_accounts`).
4. The user has confirmed the start.
