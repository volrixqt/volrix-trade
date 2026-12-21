# Instruments: underlyings, expiries, chains, keys

Every market, Delta Exchange included, answers the same tools. `segment` is `NSE_FO`, `BSE_FO`,
`MCX_FO`, `NSE_EQ`, `BSE_EQ` or `DELTA_FO`; for BTC and ETH you can leave it out.

| Question | Tool |
|---|---|
| Which underlyings does a market have? | `list_underlyings` with `segment` (and `q` to search; `q` without a segment searches Delta Exchange too); paged with `offset` |
| Which expiries does BTC (or NIFTY) have? | `list_expiries` with `underlying` (`type` `OPT` or `FUT`) |
| The option chain of an expiry | `get_option_chain` with `underlying` and `expiry` (`nearest`, `next`, `monthly`, `next_monthly` or a date); `around` with a price lists only the strikes nearest it |
| Futures and perpetuals | `list_futures` with `underlying`: for BTC and ETH the perpetual (`BTCUSD`, `ETHUSD`) comes first |
| One contract's instrument key | `resolve_instrument` with `underlying`, `type` (`CE`, `PE`, `FUT`), `expiry` and `strike` |
| Search by text | `search_instruments` with `q` (e.g. `NIFTY 26000 CE`, `BTC`) |
| One instrument with its broker symbols | `get_instrument` with its key |
| The underlying's price | `get_underlying_price` |

Instrument keys look like `NSE_FO:47357` or `DELTA_FO:27`. Strategy code doesn't need keys: it picks
contracts with `strikeSelection` / `getOptSymbol` (see `strategy_code`). Keys are for
`place_order`, the price tools and history.

Delta Exchange: options expire at 17:30 IST: `daily` every day, `weekly` on Fridays, `monthly` on
the last Friday. `list_expiries` marks the last expiry of each month `monthly`. Strike prices are in
USD. Strategies trade BTC and ETH only; the other Delta perpetuals are listed for manual orders.
