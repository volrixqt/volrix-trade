# Accounts and markets

## Which segment for which market

| Market | `segment` | Underlyings | Hours (IST) |
|---|---|---|---|
| NSE F&O | `NSE_FO` | NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTYNXT50, stock F&O such as RELIANCE | 09:15–15:45 by default, trading days |
| BSE F&O | `BSE_FO` | SENSEX, BANKEX | 09:15–15:45 by default, trading days |
| MCX | `MCX_FO` | CRUDEOIL, CRUDEOILM, NATURALGAS, GOLD, SILVER, … | from 09:00 into the evening |
| NSE cash | `NSE_EQ` | Stocks | 09:15–15:30 |
| Delta Exchange | `DELTA_FO` | BTC, ETH (options and perpetuals) | round the clock, every day |

- Leave `segment` out and it follows the symbol: BTC and ETH become `DELTA_FO`, an index or stock
  its F&O segment.
- BTC or ETH with a segment other than `DELTA_FO` is refused, and so is any symbol other than BTC
  or ETH with `DELTA_FO`.
- `list_underlyings` (with `segment`) lists what each market has.

## Accounts

`list_accounts` lists the broker accounts with their ids, brokers and login state.

- **The Paper account** (broker `paper`) simulates fills from live prices and places no real orders.
  Every instance has one. It trades every market, Delta Exchange included.
- Every other account trades real money on its broker.
- Two Zerodha Kite accounts can have the same `client_id` with different API keys. They are one
  account at the broker: the same funds, orders and positions, so don't add their funds together. A
  strategy linked to both trades twice on it.
- A strategy trades on the accounts linked to it, each with a lot multiplier. Its **kind** comes
  from them: `paper` (only the Paper account), `live` (only real accounts), `live_paper` (both:
  real orders, and the same trades simulated on Paper), `none` (nothing enabled: it can't start).

Rules checked when you save:

- A BTC or ETH strategy (`DELTA_FO`) takes **only Delta Exchange accounts and the Paper account**.
- Any other strategy takes any account **except** a Delta Exchange account.
- `create_strategy` without `accounts` links the Paper account only.

## Testing without real orders (BTC too)

Create the strategy with the Paper account only (leave `accounts` out, or send the Paper
account's id) and start it. Its legs, fills, logs and P&L show as for a live strategy, under
`mode` `paper`, and nothing reaches a broker. This works for BTC and ETH on Delta Exchange as for
NIFTY: the Paper account fills Delta options and perpetuals from Delta's prices.

When it behaves as you expect, add a real account with `add_strategy_account` (it applies from the
next entry). Keep the Paper account linked as well (`live_paper`) to compare the simulated fills
with the real ones, or remove it.

## Lots and multipliers

A leg's `lots` in the code are strategy lots. Each account trades `lots × multiplier` of the
instrument's lot (NIFTY 65 units, one Delta contract 0.001 BTC or 0.01 ETH). Change a multiplier
with `update_strategy_account`; open legs keep their size.
