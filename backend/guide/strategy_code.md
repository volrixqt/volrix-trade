# Writing a strategy for this instance

A strategy is one Python class that extends `Strategy`. The same class runs on NSE, BSE, MCX and
Delta Exchange; the market comes from the strategy's parameters (`symbol`, `segment`), not from the
code. Code saved on volrix.ai usually runs unchanged: its imports are accepted, and a run call at
the end of the file only gives the parameters' defaults. Nothing in the
code chooses accounts, quantity multipliers or leverage: those are settings of the saved strategy.

## The class

```python
class MyStrategy(Strategy):
    def init(self):
        self.done = False

    def onNewDay(self):
        self.done = False

    def minTrigger(self):
        pass

    def onCandleClose(self):
        pass

    def onEnd(self):
        pass
```

- No import is needed: `Strategy`, `datetime` (the module), `math`, `np`, `pd` and `pl` are
  provided. The imports of strategies saved on volrix.ai also work.
- `init()` runs once when the strategy starts; `onNewDay()` at the start of each trading day.
- `minTrigger()` runs every minute; `onCandleClose()` once per candle of the strategy's
  `timeframe` (every minute with timeframe 1). Put entries and exits in one of them.
- `onEnd()` runs only when the run ends (stopped with square-off, or the end of a run with
  autorun off), not on a plain stop or restart.
- Keep state in attributes of `self` (set them in `init`).
- `print(...)` writes a line to the strategy's log (`get_strategy_logs`).
- The code runs in a sandbox: no files, network, processes, `eval`/`exec`, or private (`_…`) and
  dunder attributes. `check_strategy_code` names the line of each problem.

## Time

- `self.candleTime` is the end of the minute that just closed (`datetime.time`, IST):
  `self.candleTime == datetime.time(9, 20)` in `minTrigger` runs once the 09:19 minute has closed,
  a moment after 09:20:00. Entries pick strikes from that closed minute's prices.
- `self.currentDay` is the date, `self.currentCandle` the candle's datetime.
- Workspace defaults are 09:15–15:45 for NSE and BSE F&O and 09:15–15:30 for cash.
  MCX runs from 09:00 into the evening, Delta Exchange round the clock
  (00:00–24:00 IST, every day). `get_market_hours` and `get_market_calendar` have the hours and
  holidays.

## Legs

A leg is one position the leg handler keeps: it places the orders on every linked account and
protects it with its stop and target even while the strategy is stopped or restarting.

```python
self.addLeg(
    "sell",                                              # "buy" or "sell"
    "CE",                                                # "CE", "PE" or "FUT"
    lots=1,                                              # strategy lots; each account multiplies them
    strikeSelection={"strikeBy": "moneyness", "strikeVal": 0},
    expiry={"expType": "weekly", "expNo": 0},
    SL={"isSL": True, "SLon": "%", "SLvalue": 25},
    target={"isTarget": False, "targetOn": "val", "targetValue": 0},
    trailSL={"isTrailSL": False, "trailSLon": "val", "trailSL_X": 0, "trailSL_Y": 0},
    legName="CE",
)
```

- `strikeSelection`: `strikeBy` `moneyness` with `strikeVal` 0 (ATM), 1 (one strike in the money),
  -1 (one out of the money); or `premium near` / `premium above` / `premium below` with a premium;
  or `delta near` / `delta above` / `delta below` with a delta. Or give `symbol=` (from
  `getOptSymbol`) instead.
- `expiry`: `expType` `weekly` or `monthly` (index options; BANKNIFTY and stocks have monthly only),
  `daily`, `weekly` or `monthly` on Delta, with `expNo` 0 for the nearest, 1 for the next.
- `SL` and `target`: `SLon` / `targetOn` `%` (percent of the entry price) or `val` (points). For a
  sold option, the stop is above the entry: `SLvalue` 25 with `%` exits when the premium rises 25%.
- `trailSL`: every `trailSL_X` of favourable move, the stop moves `trailSL_Y`.
- `reEntrySL` / `reEntryTg`: `{"isReEntry": True, "reEntryOn": "asap", "reEntryVal": 0,
  "reEntryMaxNo": 2}` re-enters after a stop or target.
- `legName` names the leg so you can exit or inspect it later (`self.squareoffLeg("CE")`,
  `self.is_LEG("CE")`).
- `lots` are strategy lots: each account trades `lots × its multiplier`. Never multiply by the lot
  size yourself.

## Choosing contracts in code

- `self.getOptSymbol({"by": "moneyness", "at": 0}, {"expType": "weekly", "expNo": 0}, "CE")`
  returns the ATM call's symbol, or None (and a "Symbol not found" log line saying why).
  `by` also takes `strike` (a step count on index options, the strike price on stocks and Delta),
  `premium near`, `delta near` and so on.
- `self.getATM()` is the ATM strike, `self.getExpiry("weekly", 0)` the expiry,
  `self.calculateDTE("weekly", 0)` the trading days to it, `self.getLotSize` the lot size.
- `self.calculateCalendarDTE("weekly", 0)` counts every day to the expiry, weekends and holidays included. On a Friday
  with a Tuesday expiry it returns 4 where `calculateDTE` returns 2. Both are 0 on expiry day. On a leg,
  `leg.calendar_DTE` and `leg.entry_calendar_DTE` are the calendar-day forms of `leg.DTE` and `leg.entry_DTE`. On Delta
  all of them count calendar days.
- `lots` and `qty` are different: `lots=1` is one lot, and `qty` is lots × `self.getLotSize`. On MCX, as in the
  backtester, `getLotSize` is the rupees one lot moves per point, not the exchange quantity: one lot is `qty=100` on
  GOLD, `qty=10` on GOLDM (a 100 g contract) and `qty=5000` on ZINC. Prefer `lots`.

## Exits

- Stops and targets on the leg exit it by themselves.
- `self.squareoffLeg("CE")` exits one leg; `self.square_off_all_positions(remark="…")` exits all.
- An intraday strategy (`params.intraday` true, the default) is squared off at the session's end
  anyway; set your own earlier exit time if you want one.
- `self.stop_backtest()` (or `self.finish`) stops the strategy's code until the next trading day. It doesn't exit
  anything itself, so square off first.
- `self.trail_leg_sl("CE", 90)` moves the stop of the leg named `CE`.

## Delta Exchange (BTC, ETH)

- Same class, with `symbol` `BTC` or `ETH` and `segment` `DELTA_FO` in the parameters.
- Expiries: `daily` (every day 17:30 IST), `weekly` (Fridays), `monthly` (last Friday).
  `addLeg` defaults to `{"expType": "daily", "expNo": 0}`.
- A leg exits on the 17:28 candle of its expiry day; `getOptSymbol` returns None for an expiry from
  then on.
- `lots` are whole contracts (BTC 0.001 BTC, ETH 0.01 ETH each). Prices and P&L are in USD.
- The perpetual is `addLeg("buy", "FUT", segment="FUT", lots=1, …)`.
- `getOptSymbol` takes the same strike dict: `{"by": "moneyness", "at": 0}`, or
  `{"by": "strike", "at": 60000}` for one strike price.
- `self.log` isn't available on Delta: use `print`.

See `examples` for complete strategies.
