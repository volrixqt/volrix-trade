# Orders and execution

Before starting a strategy, check its enabled accounts, execution settings, lot sizes and schedule. One strategy can use multiple accounts. Each live account can produce real orders even when Paper is linked too.

## Index option levels

NSE and BSE index option stops and targets use the nearest premium tick. Half ticks round up.
Trailing stops retain fractional progress between ticks. Spot thresholds and fill prices keep their original precision.

## Monitoring

Compare the strategy's legs with the Orders page and the broker's positions. A request can produce several child orders. Check the filled quantity and remaining quantity on each account. A pending, partially filled or unknown outcome needs reconciliation before retrying.

Stopping a process or closing the browser does not confirm that an open order was cancelled or a position was closed. Verify the broker's current records. See the [action guide](../backend/guide/safety.md) and [monitoring guide](../backend/guide/monitoring.md).

## 8. Paper broker

The Paper account simulates fills from the prices available to the application. It needs a working market-data source. Simulated results can differ from actual fills and liquidity. Use only Paper when checking a workflow that must remain local.

## Static IPs

If a broker requires a registered IP, configure the appropriate connection in the application and confirm the reported exit address. Verify the broker-specific requirements before using live accounts.

A static IP proxy can ask for no login, a user ID and password, or an access token. Volrix sends the token as `Proxy-Authorization: Bearer <token>`, which works with HTTP and HTTPS proxies but not SOCKS5. For a proxy listed as `https://proxy.example.com:8443`, choose the type **HTTPS**, the host `proxy.example.com` and the port `8443`.

The check shows the IPv4 address when the proxy has both. If your provider gave you an IPv6 address, make sure the check shows that one, and that your broker's API accepts IPv6.

Some providers only let a proxy connect to certain broker addresses. Every call of an account goes through its static IP, including automatic login, so ask the provider to allow the broker's login address too. For Zerodha Kite these are `api.kite.trade`, `kite.zerodha.com` for automatic login and `api-mobile.kite.trade` for kite-cli.
