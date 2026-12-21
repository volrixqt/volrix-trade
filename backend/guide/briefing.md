# Volrix Trade in brief

This is this instance's own guidance: its strategy SDK, accounts, markets and tools. Follow it for
code, parameters, accounts and runs on this instance. The full guide is `get_guide` (topics
strategy_code, examples, create_and_run, accounts_and_markets, instruments, monitoring, safety)
where it is available.

Strategies are built and backtested on volrix.ai: to build a new strategy or run a backtest, use
volrix.ai's MCP server (https://mcp.volrix.ai/mcp); if it isn't connected, ask the user to connect it, then bring the
strategy here with import_volrix_strategy.

Markets and segments (`params.segment`): NSE_FO (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, stock
F&O), BSE_FO (SENSEX, BANKEX), MCX_FO (CRUDEOIL, GOLD, …), NSE_EQ (cash), DELTA_FO (Delta Exchange:
BTC and ETH options and perpetuals, round the clock, options expire 17:30 IST daily, weekly on
Fridays, monthly on the last Friday). Leave segment out and it follows the symbol. The instrument
tools answer Delta too: list_underlyings, list_expiries, get_option_chain, list_futures and
resolve_instrument with underlying BTC or ETH (segment DELTA_FO or none).

Accounts: list_accounts gives the ids. The Paper account (broker paper) simulates fills from live
prices and places no real orders; every other account trades real money. A BTC or ETH strategy may
use only Delta Exchange accounts and the Paper account; any other strategy may use any account
except a Delta Exchange one. create_strategy without accounts links the Paper account only. To test
without real orders, BTC included, create the strategy with only the Paper account and start it;
add a real account later with add_strategy_account (it applies from the next entry).

Workflow: check_strategy_code (code, class_name) → fix every error → create_strategy (name, code,
class_name, params {symbol, segment, timeframe 1/2/3/5/10/15/20/25/30/45/60/75/120/240 minutes,
intraday true squares off at the session's end, trading_days_by all/days/dte}, execution {product
auto}, accounts) → start_strategy. autorun on (default): runs every trading day until stopped; off:
runs its next session only. fresh=true discards saved state; without it a restart keeps managing
its open legs. A 422 names each wrong field in fields: fix those fields and call again. Code,
parameters, execution and accounts can't change while it runs.

Strategy code: one class extending Strategy, no imports needed (Strategy, datetime, math, np, pd
are provided). Callbacks: init() once, onNewDay() each day, minTrigger() every minute,
onCandleClose() per candle of the timeframe, onEnd() when the run ends. self.candleTime is the end of
the minute that just closed (datetime.time, IST); self.currentDay the date. Keep state on self; print()
writes to the log. Legs: self.addLeg("sell", "CE", lots=1, strikeSelection={"strikeBy": "moneyness",
"strikeVal": 0}, expiry={"expType": "weekly", "expNo": 0}, SL={"isSL": True, "SLon": "%", "SLvalue":
25}, legName="CE"). strikeVal 0 is ATM, 1 one strike in the money, -1 out of the money; strikeBy can
also be "premium near" or "delta near". expType weekly or monthly on index options (BANKNIFTY and
stocks: monthly), daily/weekly/monthly on Delta (addLeg's default there is daily). SL and target
take "%" or "val" (points); trailSL and reEntrySL/reEntryTg are available. lots are strategy lots:
each account multiplies them; never multiply by the lot size. self.getOptSymbol({"by": "moneyness",
"at": 0}, {"expType": "daily", "expNo": 0}, "CE") returns a symbol or None; pass it as symbol= to
addLeg. self.square_off_all_positions(remark="…") exits everything; self.squareoffLeg("CE") one leg.
On Delta a leg exits on the 17:28 candle of its expiry day; lots are whole contracts (0.001 BTC,
0.01 ETH); use print, not self.log.

```python
class NiftyShortStraddle(Strategy):
    def init(self):
        self.day_done = None

    def minTrigger(self):
        if self.candleTime == datetime.time(9, 20) and self.day_done != self.currentDay:
            for side in ("CE", "PE"):
                self.addLeg(
                    "sell",
                    side,
                    lots=1,
                    strikeSelection={"strikeBy": "moneyness", "strikeVal": 0},
                    expiry={"expType": "weekly", "expNo": 0},
                    SL={"isSL": True, "SLon": "%", "SLvalue": 25},
                    legName=side,
                )
            self.day_done = self.currentDay
        if self.candleTime == datetime.time(15, 15):
            self.square_off_all_positions(remark="Timed exit at 15:15")
```

Params for it: {"symbol": "NIFTY", "segment": "NSE_FO", "timeframe": 1, "intraday": true}. For BTC
use {"symbol": "BTC", "segment": "DELTA_FO"}, expType "daily", times in IST, and Delta or Paper
accounts.

Monitoring: get_overview (P&L, today's legs, problems such as no_price and position_mismatch),
list_strategies, get_strategy, get_strategy_logs (before_id for older lines), list_legs and get_leg,
list_orders and get_order, list_trades, get_pnl_today, get_reconcile, list_updates. Lists come in
compact pages: pass next_offset back as offset (next_before as before for list_updates) for the
next page; the per-item tools have the full detail.

Real orders: on a strategy with a real account, start_strategy, run_strategies, the square-off and
exit tools, the leg actions, place_order, modify_order and cancel_order act on the broker. Confirm
with the user first. kill_switch without confirm returns a plan; show it, then call with
confirm=true.
