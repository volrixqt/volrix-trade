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
- Accounts: `square_off_account`, `square_off_everything`, `kill_switch`.

On a strategy with only the Paper account (kind `paper`) the same calls simulate and reach no
broker.

## Stopping everything

`kill_switch` stops the strategies trading on every account or on chosen ones and, with action
`stop_squareoff`, exits their open legs. Call it without `confirm` first: it returns the plan.
Show the plan to the user, then call it again with `confirm=true`. `pause_all_entries` stops new
entries everywhere while open legs stay protected.

## Before going live

1. `check_strategy_code` passes, and the strategy ran a session on the Paper account.
2. The real account is logged in (`list_accounts`, `check_broker_session`) and has funds
   (`get_account_funds`).
3. The multiplier is what the user asked for (`list_strategy_accounts`).
4. The user has confirmed the start.
