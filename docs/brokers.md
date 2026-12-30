# Broker compatibility

Volrix Trade includes ten broker adapters and a built-in **Paper account**. You can use one
account for market data and a different account for execution. For a first run, select only
Paper on the strategy. It simulates fills from the selected feed and needs no broker login of
its own. [Try a paper strategy](../README.md#your-first-paper-trade).

## Login and market data

All ten adapters support one-minute historical candles. **OI** means open interest in historical
derivatives candles. **Daily** covers selected Indian indices and NSE stocks. **Recommended**
means Volrix suggests the feed during setup. Backup feeds can be selected manually.

| Broker | Login for orders | Live feed | Minute OI | Daily | MCX orders |
| --- | --- | --- | --- | --- | --- |
| Zerodha Kite | Browser, kite-cli code or automatic | Recommended | Yes | Yes | Yes |
| Angel One | Browser or automatic | Recommended | Yes | Yes | Yes |
| FYERS | Browser or automatic | Recommended | Yes | Yes | Yes |
| Upstox | Browser or automatic | Recommended | Yes | Yes | No |
| 5paisa | Browser or automatic | Backup | No | Yes | Yes |
| Kotak Neo | API only | Backup | No | No | Yes |
| Pocketful | Browser or automatic | Backup | No | No | No |
| Arrow | Browser or automatic | Backup | Yes | Yes | No |
| Nubra | API only | Backup | Yes | Yes | No |
| Delta Exchange India | API key and secret | Recommended, public | Yes | No | — |

- **Zerodha Kite** has two login methods. **Kite Connect app** uses your own API key and secret.
  **kite-cli** signs in with your Kite user ID, password and a verification code through the API
  of Zerodha's [kite-cli](https://github.com/zerodha/kite-cli), and needs no app. Volrix doesn't
  save the password unless you turn on automatic login, which also needs external TOTP.
  Sessions end around 06:00 IST with either method.
  You can add the same Kite user ID more than once if each account has its own API key, for example one
  app for market data and another for orders. Kite's stream limit (3 connections of 3,000 instruments)
  is per API key. These accounts share one set of funds, orders and positions at Zerodha, so Volrix
  checks their positions together and counts their margin once in the total. If both log in
  automatically, give them login times a few minutes apart so they don't send the same TOTP code.
- **FYERS** supplies historical OI. Volrix ignores OI from its live feed.
  Subscription capacity depends on the plan.
- **Upstox** samples updates roughly once per second. **5paisa** stream limits are provisional.
  Volrix marks the other nine adapters' stream limits as verified. A backup feed can still
  have measured limits.
- **MCX** order support depends on the contract quantity conversion in Volrix. A feed can
  stream an instrument even when that broker cannot route its orders through Volrix.
  Orders go to the broker in lots or in the exchange's quantity, whichever it takes. A strategy's
  `qty` follows the backtester instead: lots × the rupees one lot moves per point. One lot is
  `qty=100` on GOLD and `qty=10` on GOLDM. `lots` means the same everywhere.
- **Delta** supports BTC and ETH options and perpetuals. Its public stream and history work
  without trading credentials.

These columns describe the implementation. Account permissions, subscriptions and available
history vary. See the [accounts and markets guide](../backend/guide/accounts_and_markets.md)
for details.

## What was checked live

The following checks were recorded in November 2026 unless a row says otherwise. Each result applies only to the
operation, account and instruments checked.

| Broker | Observed result | What that confirms |
| --- | --- | --- |
| 5paisa | MCX limit order split into two children, modified and cancelled. A stop-limit order rested until cancelled. | Placement, splitting, modification and cancellation on those contracts |
| Delta Exchange India | BTCUSD and ETH option limits appeared in the book, were modified and cancelled. | Placement, modification and cancellation on those contracts |
| FYERS, Arrow, Pocketful | Insufficient margin. The rejected order appeared with Volrix's identifier. | Order tracking on a rejection |
| Nubra | Funds check stopped the request before an order was created. | Validation response only |
| Kotak Neo (30 December) | From the registered IP, an NSE after-market order for one share was accepted and cancelled. One CRUDEOIL option lot reached Kotak as 100 units and was rejected because MCX wasn't enabled on the account. | After-market placement and cancellation, and the MCX quantity |
| Zerodha Kite, Angel One, Upstox | The broker required a registered IP. | IP restriction only |

The 25 November identifier checks called the adapters directly. Separate checks on
26 November recorded a 5paisa MCX option fill. If your broker requires a static IP,
register the outbound address of the machine or proxy used by that account.
See [orders and execution](execution.md) for monitoring and reconciliation.
