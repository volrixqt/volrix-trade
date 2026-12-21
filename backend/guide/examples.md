# Example strategies

Each example is complete: it passes `check_strategy_code`, and the line under it gives the
`create_strategy` arguments it needs. Start each on the Paper account first (no `accounts`, or the
Paper account's id), watch a session, then link real accounts.

## 1. NIFTY intraday short straddle, 25% stop per leg, timed exit

Sells the weekly ATM call and put at 09:20, each with its own 25% stop-loss, and exits whatever is
left at 15:15.

```python
class NiftyShortStraddle(Strategy):
    def init(self):
        self.entered = False
        self.exited = False

    def onNewDay(self):
        self.entered = False
        self.exited = False

    def minTrigger(self):
        if self.candleTime == datetime.time(9, 20) and not self.entered:
            for side in ("CE", "PE"):
                self.addLeg(
                    "sell",
                    side,
                    lots=1,
                    strikeSelection={"strikeBy": "moneyness", "strikeVal": 0},
                    expiry={"expType": "weekly", "expNo": 0},
                    SL={"isSL": True, "SLon": "%", "SLvalue": 25},
                    legName=side,
                    remark=f"Sell ATM {side} at 09:20",
                )
            self.entered = True
        if self.candleTime == datetime.time(15, 15) and not self.exited:
            self.square_off_all_positions(remark="Timed exit at 15:15")
            self.exited = True
```

`create_strategy`: `name` "NIFTY short straddle 0920", `code` above, `class_name`
"NiftyShortStraddle", `params` `{"symbol": "NIFTY", "segment": "NSE_FO", "timeframe": 1,
"intraday": true}`.

## 2. BTC daily short straddle on Delta Exchange

Sells the ATM call and put of today's 17:30 IST expiry at 10:00 IST with a 10% stop each, and exits
at 17:00, before the expiry-day exit at 17:28. Delta trades round the clock, so the times are IST.

```python
class BtcDailyStraddle(Strategy):
    def init(self):
        self.entered_on = None
        self.exited_on = None

    def minTrigger(self):
        expiry = {"expType": "daily", "expNo": 0}
        if self.candleTime == datetime.time(10, 0) and self.entered_on != self.currentDay:
            call = self.getOptSymbol({"by": "moneyness", "at": 0}, expiry, "CE")
            put = self.getOptSymbol({"by": "moneyness", "at": 0}, expiry, "PE")
            if call is not None and put is not None:
                for side, symbol in (("CE", call), ("PE", put)):
                    self.addLeg(
                        "sell",
                        side,
                        lots=1,
                        symbol=symbol,
                        expiry=expiry,
                        SL={"isSL": True, "SLon": "%", "SLvalue": 10},
                        legName=side,
                        autoRollover=False,
                    )
                self.entered_on = self.currentDay
            else:
                print("No ATM option to sell at 10:00")
        if self.candleTime == datetime.time(17, 0) and self.exited_on != self.currentDay:
            self.square_off_all_positions(remark="Timed exit at 17:00 IST")
            self.exited_on = self.currentDay
```

`create_strategy`: `class_name` "BtcDailyStraddle", `params` `{"symbol": "BTC", "segment":
"DELTA_FO", "timeframe": 1, "intraday": true}`. Accounts: the Paper account to test (no real
orders), a Delta Exchange account to trade. One lot is one contract, 0.001 BTC.

## 3. NIFTY short strangle by premium, one re-entry after a stop

Sells the weekly call and put whose premium is nearest 50 at 09:30 with a 30% stop, re-enters a
leg once after its stop, and exits at 15:10.

```python
class NiftyPremiumStrangle(Strategy):
    def init(self):
        self.entered = False
        self.exited = False

    def onNewDay(self):
        self.entered = False
        self.exited = False

    def minTrigger(self):
        if self.candleTime == datetime.time(9, 30) and not self.entered:
            for side in ("CE", "PE"):
                self.addLeg(
                    "sell",
                    side,
                    lots=1,
                    strikeSelection={"strikeBy": "premium near", "strikeVal": 50},
                    expiry={"expType": "weekly", "expNo": 0},
                    SL={"isSL": True, "SLon": "%", "SLvalue": 30},
                    reEntrySL={"isReEntry": True, "reEntryOn": "asap", "reEntryVal": 0, "reEntryMaxNo": 1},
                    legName=side,
                )
            self.entered = True
        if self.candleTime == datetime.time(15, 10) and not self.exited:
            self.square_off_all_positions(remark="Timed exit at 15:10")
            self.exited = True
```

`create_strategy`: `class_name` "NiftyPremiumStrangle", `params` `{"symbol": "NIFTY", "segment":
"NSE_FO", "timeframe": 1}`. For SENSEX use `"segment": "BSE_FO"`; for BANKNIFTY use
`"expType": "monthly"` (it has no weekly expiry).

## 4. ETH perpetual with a stop, a target and a trailing stop

Buys one ETH perpetual contract (0.01 ETH) at 09:00 IST with a 1% stop, a 2% target and a trailing
stop, once a day. As an intraday strategy, what is still open is squared off at midnight IST.

```python
class EthPerpetualLong(Strategy):
    def init(self):
        self.entered_on = None

    def minTrigger(self):
        if self.candleTime == datetime.time(9, 0) and self.entered_on != self.currentDay:
            self.addLeg(
                "buy",
                "FUT",
                segment="FUT",
                lots=1,
                SL={"isSL": True, "SLon": "%", "SLvalue": 1},
                target={"isTarget": True, "targetOn": "%", "targetValue": 2},
                trailSL={"isTrailSL": True, "trailSLon": "%", "trailSL_X": 0.3, "trailSL_Y": 0.3},
                legName="eth_long",
            )
            self.entered_on = self.currentDay
```

`create_strategy`: `class_name` "EthPerpetualLong", `params` `{"symbol": "ETH", "segment":
"DELTA_FO", "timeframe": 1, "intraday": true}`, `execution` `{"product": "auto"}` (Delta takes only
`auto` or `CARRYFORWARD`). With `intraday` false the position stays open overnight.
