# Monitoring

| Question | Tool |
|---|---|
| How is everything doing right now? What needs action? | `get_overview`: P&L per account and strategy, today's legs, and `issues` (for example `no_price`, `position_mismatch`) |
| Which strategies exist, and in what state? | `list_strategies` (filters: `state`, `kind`, `symbol`, `search`) |
| One strategy's settings and code | `get_strategy` |
| Why did it do that? | `get_strategy_logs`: the latest lines; `before_id` for older ones |
| Its positions | `list_legs` (`strategy_id`, `status`, `date`); `get_leg` for one leg's orders and events |
| Its orders | `list_orders` (`strategy_id`, `account_id`, `status`, `date`); `get_order` for one |
| P&L | `get_pnl_today`, `get_strategy_pnl`, `get_strategies_pnl`, `get_pnl_series` |
| Closed trades and performance | `list_trades`, `get_performance_report` |
| Does the broker agree with the legs? | `get_reconcile`; `get_broker_positions`, `get_order_book` read the broker now |
| Notifications | `list_updates` (`level`, `category`, `unread`) |
| Are the services up? | `get_system_status`, `get_strategy_services`, `get_stream_status` |

## Long lists come in pages

- `list_strategies`, `list_legs`, `list_trades`, `list_orders` and `list_underlyings` return
  `offset`, `limit` and `next_offset` (and `total` when it is known). Call again with
  `offset=next_offset` until `next_offset` is null.
- `list_updates` returns `next_before`: call again with `before=next_before`.
- `get_strategy_logs` returns lines with ids: call again with `before_id` = the first line's id for
  older lines, or `after_id` = the last id for newer ones.
- List rows are compact. The per-item tools (`get_strategy`, `get_leg`, `get_order`,
  `get_instrument`) have everything about one item.

## Common problems

- `no_price`: an open leg's instrument has had no tick for 30 s while its market is open, so its
  stop and target checks are paused. Check `get_stream_status`.
- `position_mismatch`: the broker's net position differs from the legs'. Check `get_reconcile`; if
  the position was closed at the broker, `mark_leg_flat` records it.
- A strategy in state `crashed`: read `get_strategy_logs`, fix the code with `update_strategy`, and
  start it again.
- "Symbol not found" in the log: the expiry or strike it asked for isn't listed or has no price
  that minute; the line says which.
- "No candles today" in the log: a series the strategy reads has had no candle since the session
  opened, so its latest bar is from an earlier day. Usually the data stream doesn't carry the
  instrument: check `get_stream_status` and whether every account of its selection is logged in.
