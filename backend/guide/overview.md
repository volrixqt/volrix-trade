# Volrix Trade: start here

Volrix Trade runs the owner's algo strategies on their own broker accounts, live or on the Paper
account. This guide is about this instance: its strategy SDK, run settings, accounts, markets and
tools. Follow it for code, parameters, accounts and runs on this instance.

Read a topic with `get_guide` and `topic`:

| Topic | What it covers |
|---|---|
| `strategy_code` | Writing a strategy for this instance: the class, callbacks, legs, strikes, expiries, stops, exits |
| `examples` | Complete strategies that pass `check_strategy_code`: NIFTY intraday short straddle, BTC daily straddle on Delta, NSE index options with re-entry, a Delta perpetual |
| `create_and_run` | `check_strategy_code` → `create_strategy` → `start_strategy` / `run_strategies`; parameters, execution settings, autorun, fresh, schedule |
| `accounts_and_markets` | Segments per market, which accounts a strategy may use, testing on the Paper account (BTC too) |
| `instruments` | Finding underlyings, expiries, option chains, futures and instrument keys, Delta Exchange included |
| `monitoring` | Overview, legs, logs, P&L, trades, reconcile, updates, and paging through long lists |
| `safety` | Which tools place, change or cancel real orders, and how to stop everything |

## The short version

- Strategies are built and backtested on volrix.ai. To build a new strategy or run a backtest, use
  volrix.ai's MCP server (`https://mcp.volrix.ai/mcp`); if it isn't connected, ask the user to connect it. Then
  bring the strategy here with `import_volrix_strategy`.
- A strategy is one Python class extending `Strategy`. `check_strategy_code` checks it without
  saving; `create_strategy` saves it with its parameters (`symbol`, `segment`, `timeframe`, …) and
  accounts; `start_strategy` runs it.
- A strategy trades on the accounts linked to it. The Paper account simulates fills and places no
  real orders; every other account trades real money. Test on the Paper account first.
- BTC and ETH trade on Delta Exchange: `segment` `DELTA_FO`, Delta Exchange accounts or the Paper
  account. NIFTY, BANKNIFTY and other NSE F&O are `NSE_FO`; SENSEX and BANKEX `BSE_FO`; MCX
  commodities `MCX_FO`.
- Lists are paged: a long list returns `next_offset` (or `next_before`); pass it back for the
  next page. Per-item tools (`get_strategy`, `get_leg`, `get_order`) have the full detail.
- Tools marked destructive place, change or cancel real orders or stop trading: confirm with the
  user first.
